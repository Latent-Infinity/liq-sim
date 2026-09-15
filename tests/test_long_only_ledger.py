"""DEV_SMOKE_ONLY hand-calculated accounting checks; no market evidence."""

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from liq.sim.long_only_ledger import (
    LongOnlyLedger,
    MissingMarkError,
    modeled_rotation_excess_return,
    modeled_round_trip_return,
)

D = Decimal
NOW = datetime(2024, 1, 2, 15, tzinfo=UTC)


def test_overlapping_holdings_keep_their_entry_quantities() -> None:
    ledger = LongOnlyLedger(D("1000"))
    first = ledger.buy("AAPL", D("400"), D("10"), D("0"), NOW)
    ledger.buy("MSFT", D("200"), D("20"), D("0"), NOW)
    ledger.sell("AAPL", first.quantity, D("12"), D("0"), NOW)

    assert ledger.mark({"MSFT": D("18")}, NOW) == D("1060")
    assert ledger.quantities == {"MSFT": D("10")}
    assert ledger.cash == D("880")


def test_round_trip_charges_costs_inside_cash_budget() -> None:
    ledger = LongOnlyLedger(D("101"))
    buy = ledger.buy("AAPL", D("101"), D("10"), D("100"), NOW)

    assert buy.quantity == D("10")
    assert buy.commission == D("1")
    assert ledger.cash == 0
    sell = ledger.sell("AAPL", buy.quantity, D("11"), D("100"), NOW)
    assert sell.commission == D("1.1")
    assert ledger.mark({}, NOW) == D("108.9")
    assert ledger.quantities == {}


@pytest.mark.parametrize("price,bps", [("3", "1"), ("7.31", "13"), ("123.456", "7.89")])
def test_fractional_quantity_never_spends_more_than_budget(price: str, bps: str) -> None:
    ledger = LongOnlyLedger(D("1"))
    fill = ledger.buy("AAPL", D("1"), D(price), D(bps), NOW)

    assert D("0") <= ledger.cash < D("1e-25")
    assert fill.quantity * fill.price + fill.commission <= D("1")


def test_partial_sell_preserves_unsold_quantity() -> None:
    ledger = LongOnlyLedger(D("100"))
    ledger.buy("AAPL", D("100"), D("10"), D("0"), NOW)
    ledger.sell("aapl", D("3"), D("12"), D("0"), NOW)

    assert ledger.quantities == {"AAPL": D("7")}
    assert ledger.mark({"AAPL": D("11")}, NOW) == D("113")


def test_cash_and_oversell_rejections_leave_ledger_unchanged() -> None:
    ledger = LongOnlyLedger(D("100"))
    buy = ledger.buy("AAPL", D("50"), D("10"), D("0"), NOW)

    with pytest.raises(ValueError, match="cash"):
        ledger.buy("MSFT", D("51"), D("10"), D("0"), NOW)
    with pytest.raises(ValueError, match="held"):
        ledger.sell("AAPL", D("6"), D("10"), D("0"), NOW)
    with pytest.raises(ValueError, match="held"):
        ledger.sell("MSFT", D("1"), D("10"), D("0"), NOW)
    assert ledger.cash == D("50")
    assert ledger.fills == (buy,)


def test_missing_mark_does_not_reuse_entry_price_or_advance_clock() -> None:
    ledger = LongOnlyLedger(D("100"))
    ledger.buy("AAPL", D("50"), D("10"), D("0"), NOW)

    with pytest.raises(MissingMarkError) as caught:
        ledger.mark({}, NOW + timedelta(days=1))
    assert caught.value.symbol == "AAPL"
    assert ledger.mark({"AAPL": D("9")}, NOW) == D("95")


@pytest.mark.parametrize("value", ["0", "-1", "NaN", "Infinity", "-Infinity"])
def test_invalid_prices_and_sizes_are_rejected(value: str) -> None:
    ledger = LongOnlyLedger(D("100"))
    ledger.buy("AAPL", D("50"), D("10"), D("0"), NOW)

    with pytest.raises(ValueError):
        ledger.buy("AAPL", D(value), D("1"), D("0"), NOW)
    with pytest.raises(ValueError):
        ledger.buy("AAPL", D("1"), D(value), D("0"), NOW)
    with pytest.raises(ValueError):
        ledger.sell("AAPL", D(value), D("1"), D("0"), NOW)
    with pytest.raises(ValueError):
        ledger.sell("AAPL", D("1"), D(value), D("0"), NOW)
    with pytest.raises(ValueError):
        ledger.mark({"AAPL": D(value)}, NOW)
    assert ledger.cash == D("50")
    assert len(ledger.fills) == 1


@pytest.mark.parametrize("value", ["-1", "NaN", "Infinity", "-Infinity"])
def test_invalid_cost_and_initial_cash_are_rejected(value: str) -> None:
    with pytest.raises(ValueError):
        LongOnlyLedger(D(value))
    ledger = LongOnlyLedger(D("100"))
    ledger.buy("AAPL", D("50"), D("10"), D("0"), NOW)

    with pytest.raises(ValueError):
        ledger.buy("AAPL", D("1"), D("1"), D(value), NOW)
    with pytest.raises(ValueError):
        ledger.sell("AAPL", D("1"), D("1"), D(value), NOW)


@pytest.mark.parametrize(
    "timestamp",
    [
        NOW.replace(tzinfo=None),
        NOW.astimezone(timezone(timedelta(hours=1))),
        NOW - timedelta(minutes=1),
    ],
)
def test_invalid_clock_rejected_for_all_operations(timestamp: datetime) -> None:
    ledger = LongOnlyLedger(D("100"))
    ledger.buy("AAPL", D("50"), D("10"), D("0"), NOW)

    with pytest.raises(ValueError, match="timestamp"):
        ledger.buy("AAPL", D("1"), D("1"), D("0"), timestamp)
    with pytest.raises(ValueError, match="timestamp"):
        ledger.sell("AAPL", D("1"), D("1"), D("0"), timestamp)
    with pytest.raises(ValueError, match="timestamp"):
        ledger.mark({"AAPL": D("10")}, timestamp)


def test_successful_mark_advances_clock() -> None:
    ledger = LongOnlyLedger(D("100"))
    ledger.mark({}, NOW + timedelta(minutes=1))

    with pytest.raises(ValueError, match="timestamp"):
        ledger.buy("AAPL", D("1"), D("1"), D("0"), NOW)


def test_fills_are_deterministic_and_failed_orders_do_not_consume_ids() -> None:
    first, second = LongOnlyLedger(D("100")), LongOnlyLedger(D("100"))
    with pytest.raises(ValueError):
        first.buy("?", D("1"), D("1"), D("0"), NOW)
    for ledger in (first, second):
        ledger.buy("AAPL", D("50"), D("10"), D("0"), NOW)
        ledger.sell("AAPL", D("1"), D("12"), D("0"), NOW)

    assert first.fills == second.fills
    assert first.fills[0].fill_id != first.fills[1].fill_id
    assert first.fills[0].fill_id.version == 5
    copy = dict(first.quantities)
    copy["AAPL"] = D("0")
    assert first.quantities["AAPL"] == D("4")


def test_sell_cost_cannot_exceed_gross_proceeds() -> None:
    ledger = LongOnlyLedger(D("10"))
    ledger.buy("AAPL", D("10"), D("10"), D("0"), NOW)

    with pytest.raises(ValueError, match="bps"):
        ledger.sell("AAPL", D("1"), D("10"), D("20000"), NOW)
    assert ledger.quantities == {"AAPL": D("1")}


def test_modeled_return_matches_cash_budget_round_trip() -> None:
    ledger = LongOnlyLedger(D("101"))
    buy = ledger.buy("AAPL", D("101"), D("10"), D("100"), NOW)
    ledger.sell("AAPL", buy.quantity, D("11"), D("100"), NOW)

    assert modeled_round_trip_return(D("10"), D("11"), D("100")) == float(
        ledger.cash / D("101") - 1
    )


@pytest.mark.parametrize("bps", ["-1", "10000", "10001", "NaN", "Infinity"])
def test_modeled_return_rejects_invalid_cost(bps: str) -> None:
    with pytest.raises(ValueError):
        modeled_round_trip_return(D("10"), D("11"), D(bps))


@pytest.mark.parametrize("price", ["0", "-1", "NaN", "Infinity"])
def test_modeled_return_rejects_invalid_price(price: str) -> None:
    with pytest.raises(ValueError):
        modeled_round_trip_return(D(price), D("10"), D("0"))
    with pytest.raises(ValueError):
        modeled_round_trip_return(D("10"), D(price), D("0"))


def test_rotation_return_includes_core_sale_and_repurchase_costs() -> None:
    result = modeled_rotation_excess_return(D("10"), D("11"), D("20"), D("21"), D("100"), D("200"))
    expected = (D("0.98") / D("1.02")) * (D("10.89") / D("10.10")) - D("1.05")

    assert result == float(expected)
    assert modeled_rotation_excess_return(D("10"), D("10"), D("20"), D("20"), D("0"), D("200")) < 0


def test_rotation_without_core_fees_equals_stock_net_less_passive_return() -> None:
    result = modeled_rotation_excess_return(D("10"), D("11"), D("20"), D("21"), D("100"), D("0"))

    assert result == pytest.approx(modeled_round_trip_return(D("10"), D("11"), D("100")) - 0.05)


@pytest.mark.parametrize("value", ["0", "-1", "NaN", "Infinity"])
def test_rotation_rejects_invalid_benchmark_prices(value: str) -> None:
    with pytest.raises(ValueError):
        modeled_rotation_excess_return(D("10"), D("11"), D(value), D("20"), D("0"), D("0"))
    with pytest.raises(ValueError):
        modeled_rotation_excess_return(D("10"), D("11"), D("20"), D(value), D("0"), D("0"))


@pytest.mark.parametrize("value", ["-1", "10000", "NaN", "Infinity"])
def test_rotation_rejects_invalid_costs(value: str) -> None:
    with pytest.raises(ValueError):
        modeled_rotation_excess_return(D("10"), D("11"), D("20"), D("21"), D(value), D("0"))
    with pytest.raises(ValueError):
        modeled_rotation_excess_return(D("10"), D("11"), D("20"), D("21"), D("0"), D(value))
