from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext

import pytest
from liq.core import CashMovement
from liq.core.enums import Currency

from liq.sim.long_only_ledger import LedgerInputError, LongOnlyLedger

PAYMENT = datetime(2025, 1, 9, 14, 30, tzinfo=UTC)


def movement() -> CashMovement:
    return CashMovement(
        timestamp=PAYMENT,
        amount=Decimal("0.480404"),
        currency=Currency.USD,
        movement_type="dividend",
        description="Software cash mechanics; TSM 2Q24 net rate per issuer disclosure",
    )


def test_dividend_cash_credits_once_without_fabricating_a_fill() -> None:
    ledger = LongOnlyLedger(Decimal(0))
    ledger.apply_cash_movement("tsm-2024-12", movement())
    assert ledger.cash == Decimal("0.480404")
    assert ledger.mark({}, PAYMENT) == ledger.cash
    assert ledger.fills == ()
    assert ledger.cash_movements == (("tsm-2024-12", movement()),)
    with pytest.raises(LedgerInputError):
        ledger.apply_cash_movement("tsm-2024-12", movement())
    assert ledger.cash == Decimal("0.480404")


@pytest.mark.parametrize("identity", ["", " "])
def test_empty_identity_leaves_cash_unchanged(identity: str) -> None:
    ledger = LongOnlyLedger(Decimal(0))
    with pytest.raises(LedgerInputError):
        ledger.apply_cash_movement(identity, movement())
    assert ledger.cash == 0
    assert ledger.cash_movements == ()


def test_unsupported_currency_type_amount_or_clock_does_not_mutate() -> None:
    ledger = LongOnlyLedger(Decimal(0))
    invalid = (
        movement().model_copy(update={"currency": Currency.EUR}),
        movement().model_copy(update={"movement_type": "deposit"}),
        movement().model_copy(update={"amount": Decimal("-1")}),
        movement().model_copy(update={"amount": Decimal("NaN")}),
        movement().model_copy(update={"timestamp": PAYMENT.replace(tzinfo=None)}),
    )
    for item in invalid:
        with pytest.raises(LedgerInputError):
            ledger.apply_cash_movement("rejected", item)
        assert ledger.cash == 0
        assert ledger.cash_movements == ()
    ledger.mark({}, PAYMENT + timedelta(minutes=1))
    with pytest.raises(LedgerInputError):
        ledger.apply_cash_movement("backdated", movement())
    assert ledger.cash == 0


def test_cash_addition_is_exact_with_low_caller_precision() -> None:
    ledger = LongOnlyLedger(Decimal("0.480404"))
    with localcontext(prec=2):
        ledger.apply_cash_movement("second-unit", movement())
    assert ledger.cash == Decimal("0.960808")
