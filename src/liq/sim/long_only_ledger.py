"""Fixed-quantity cash accounting for modeled long-only executions."""

from collections.abc import Mapping
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, Decimal, localcontext
from math import isfinite
from types import MappingProxyType
from uuid import NAMESPACE_URL, uuid5

from liq.core import CashMovement, Fill
from liq.core.enums import Currency, OrderSide

from liq.sim.accounting import AccountState


class LedgerInputError(ValueError):
    def __init__(self, field: str, reason: str) -> None:
        self.field = field
        super().__init__(f"{field}: {reason}")


class MissingMarkError(ValueError):
    def __init__(self, symbol: str) -> None:
        self.symbol = symbol
        super().__init__(f"Missing mark for held symbol {symbol}")


def _positive(value: Decimal, field: str) -> None:
    if not value.is_finite() or value <= 0:
        raise LedgerInputError(field, "must be finite and positive")


def _cost_rate(per_side_bps: Decimal) -> Decimal:
    if not per_side_bps.is_finite() or not 0 <= per_side_bps < 10000:
        raise LedgerInputError("per_side_bps", "must be finite and in [0, 10000)")
    return per_side_bps / Decimal("10000")


def modeled_round_trip_return(
    entry_price: Decimal, exit_price: Decimal, per_side_bps: Decimal
) -> float:
    """Return net of proportional modeled costs on an inclusive cash budget."""
    return _finite_return(_modeled_growth(entry_price, exit_price, per_side_bps) - 1)


def modeled_rotation_excess_return(
    entry_price: Decimal,
    exit_price: Decimal,
    benchmark_entry_price: Decimal,
    benchmark_exit_price: Decimal,
    per_side_bps: Decimal,
    benchmark_per_side_bps: Decimal,
) -> float:
    """Core-funded stock return less passive core return, including core turnover.

    The stock leg is funded by selling the benchmark and closes by repurchasing it.
    The comparison continues holding the benchmark without those execution costs.
    """
    stock_growth = _modeled_growth(entry_price, exit_price, per_side_bps)
    _positive(benchmark_entry_price, "benchmark_entry_price")
    _positive(benchmark_exit_price, "benchmark_exit_price")
    core_rate = _cost_rate(benchmark_per_side_bps)
    rotation_growth = (1 - core_rate) / (1 + core_rate) * stock_growth
    return _finite_return(rotation_growth - benchmark_exit_price / benchmark_entry_price)


def _modeled_growth(entry_price: Decimal, exit_price: Decimal, per_side_bps: Decimal) -> Decimal:
    _positive(entry_price, "entry_price")
    _positive(exit_price, "exit_price")
    rate = _cost_rate(per_side_bps)
    return exit_price * (1 - rate) / (entry_price * (1 + rate))


def _finite_return(value: Decimal) -> float:
    result = float(value)
    if not isfinite(result):
        raise LedgerInputError("return", "exceeds finite float range")
    return result


class LongOnlyLedger:
    """Mutable ledger with immediate settlement, fixed holdings and explicit marks.

    Execution costs are charged once as commission against the supplied raw price.
    Callers supply cost-book parameters and externally determined trade budgets.
    """

    def __init__(self, initial_cash: Decimal) -> None:
        if not initial_cash.is_finite() or initial_cash < 0:
            raise LedgerInputError("initial_cash", "must be finite and nonnegative")
        self._account = AccountState(cash=initial_cash)
        self._fills: list[Fill] = []
        self._cash_movements: dict[str, CashMovement] = {}
        self._timestamp: datetime | None = None

    @property
    def cash(self) -> Decimal:
        return self._account.cash

    @property
    def quantities(self) -> Mapping[str, Decimal]:
        return MappingProxyType(
            {
                symbol: record.net_quantity
                for symbol, record in self._account.positions.items()
                if record.net_quantity > 0
            }
        )

    @property
    def fills(self) -> tuple[Fill, ...]:
        return tuple(self._fills)

    @property
    def cash_movements(self) -> tuple[tuple[str, CashMovement], ...]:
        return tuple(self._cash_movements.items())

    def apply_cash_movement(self, identity: str, movement: CashMovement) -> None:
        self._check_timestamp(movement.timestamp)
        if not identity.strip() or identity in self._cash_movements:
            raise LedgerInputError("identity", "must be nonempty and previously unapplied")
        if movement.currency != Currency.USD or movement.movement_type != "dividend":
            raise LedgerInputError("cash_movement", "only USD dividends are supported")
        if not movement.amount.is_finite() or movement.amount < 0:
            raise LedgerInputError("amount", "must be finite and nonnegative")
        precision = 1 + sum(
            len(value.as_tuple().digits) + abs(int(value.as_tuple().exponent))
            for value in (self.cash, movement.amount)
        )
        with localcontext(prec=precision):
            updated_cash = self.cash + movement.amount
        self._cash_movements[identity] = movement
        self._account.cash = updated_cash
        self._timestamp = movement.timestamp

    def buy(
        self,
        symbol: str,
        notional: Decimal,
        price: Decimal,
        per_side_bps: Decimal,
        timestamp: datetime,
    ) -> Fill:
        """Spend at most the cash budget, including all-in proportional costs."""
        self._check_timestamp(timestamp)
        _positive(notional, "notional")
        _positive(price, "price")
        rate = _cost_rate(per_side_bps)
        if notional > self.cash:
            raise LedgerInputError("cash", "insufficient for buy budget")
        with localcontext() as context:
            context.rounding = ROUND_DOWN
            quantity = notional / (price * (1 + rate))
        while quantity * price + quantity * price * rate > notional:
            quantity = quantity.next_minus()
        fill = self._new_fill(symbol, OrderSide.BUY, quantity, price, rate, timestamp)
        self._record(fill)
        return fill

    def sell(
        self,
        symbol: str,
        quantity: Decimal,
        price: Decimal,
        per_side_bps: Decimal,
        timestamp: datetime,
    ) -> Fill:
        """Sell an existing fixed quantity without permitting short exposure."""
        self._check_timestamp(timestamp)
        _positive(quantity, "quantity")
        _positive(price, "price")
        rate = _cost_rate(per_side_bps)
        fill = self._new_fill(symbol, OrderSide.SELL, quantity, price, rate, timestamp)
        if fill.quantity > self.quantities.get(fill.symbol, Decimal("0")):
            raise LedgerInputError("quantity", "exceeds held quantity")
        self._record(fill)
        return fill

    def mark(self, marks: Mapping[str, Decimal], timestamp: datetime) -> Decimal:
        """Value every held symbol at its supplied mark; missing marks are errors."""
        self._check_timestamp(timestamp)
        equity = self.cash
        for symbol, quantity in self.quantities.items():
            if symbol not in marks:
                raise MissingMarkError(symbol)
            price = marks[symbol]
            _positive(price, f"mark[{symbol}]")
            equity += quantity * price
        self._timestamp = timestamp
        return equity

    def _check_timestamp(self, timestamp: datetime) -> None:
        if timestamp.utcoffset() != timedelta(0):
            raise LedgerInputError("timestamp", "must be timezone-aware UTC")
        if self._timestamp is not None and timestamp < self._timestamp:
            raise LedgerInputError("timestamp", "must be nondecreasing")

    def validate_timestamp(self, timestamp: datetime) -> None:
        self._check_timestamp(timestamp)

    def advance_timestamp(self, timestamp: datetime) -> None:
        self._check_timestamp(timestamp)
        self._timestamp = timestamp

    def _new_fill(
        self,
        symbol: str,
        side: OrderSide,
        quantity: Decimal,
        price: Decimal,
        rate: Decimal,
        timestamp: datetime,
    ) -> Fill:
        sequence = len(self._fills) + 1
        return Fill(
            fill_id=uuid5(NAMESPACE_URL, f"liq.sim.long_only_ledger/fill/{sequence}"),
            client_order_id=uuid5(NAMESPACE_URL, f"liq.sim.long_only_ledger/order/{sequence}"),
            symbol=symbol,
            side=side,
            quantity=quantity,
            price=price,
            commission=quantity * price * rate,
            timestamp=timestamp,
        )

    def _record(self, fill: Fill) -> None:
        self._account.apply_fill(fill)
        self._fills.append(fill)
        self._timestamp = fill.timestamp
