"""Tests for 0.7.3: cost comparison only with full tariff coverage, supplier of a bill.

All numbers and names are synthetic.
"""

from datetime import date, timedelta

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.energy_tracker.calc import (
    PROFILES,
    ConsumptionModel,
    Reading,
    Tariff,
    bill_provider,
    billing_forecast,
    compare_bill,
    suggest_bill_kind,
    tariff_for_period,
)
from custom_components.energy_tracker.const import DOMAIN

FLAT = PROFILES["flat"]
TODAY = date(2026, 1, 15)
YEAR = (date(2025, 1, 1), date(2025, 12, 31))
MODEL = ConsumptionModel([Reading(date(2023, 12, 31), 1000.0), Reading(date(2026, 1, 10), 2500.0)], FLAT)


# ------------------------------------------------------------ cost comparison


def test_costs_compared_only_with_full_tariff_coverage() -> None:
    """A tariff for 11 % of the period: no comparison of costs and result."""
    partial = Tariff("c", date(2025, 11, 22), None, unit_price=0.3, base_price=10, provider="A")
    own = billing_forecast(MODEL, [partial], YEAR, TODAY)
    assert 0 < own["cost_coverage"] < 0.2
    bill = {
        "start_date": "2025-01-01",
        "end_date": "2025-12-31",
        "consumption": 700,
        "total_cost": 300.0,
        "advances_paid": 280.0,
    }
    comparison = compare_bill(bill, own, [partial])
    assert comparison["total_cost"] is None
    assert comparison["balance"] is None
    assert comparison["advances"] is None
    assert comparison["cost_coverage"] == pytest.approx(own["cost_coverage"])
    # the consumption is still compared
    assert comparison["consumption"] is not None

    full = Tariff("c", date(2024, 1, 1), None, unit_price=0.3, base_price=10, provider="A")
    own = billing_forecast(MODEL, [full], YEAR, TODAY)
    comparison = compare_bill(bill, own, [full])
    assert comparison["total_cost"]["own"] == pytest.approx(own["total_cost"])
    assert comparison["balance"] is not None


# ------------------------------------------------------------ supplier


A = Tariff("a", date(2024, 1, 1), date(2025, 3, 31), provider="Supplier A")
B = Tariff("b", date(2025, 4, 1), None, provider="Supplier B")


def test_tariff_for_period_largest_overlap() -> None:
    assert tariff_for_period([A, B], date(2025, 1, 1), date(2025, 12, 31)) is B
    assert tariff_for_period([A, B], date(2024, 6, 1), date(2025, 5, 31)) is A
    assert tariff_for_period([A], date(2025, 6, 1), date(2025, 7, 1)) is None


def test_bill_provider_entered_or_derived() -> None:
    bill = {"start_date": "2024-06-01", "end_date": "2025-05-31"}
    assert bill_provider(bill, [A, B]) == ("Supplier A", True)
    assert bill_provider({**bill, "provider": " Supplier C "}, [A, B]) == ("Supplier C", False)
    assert bill_provider({**bill, "provider": ""}, []) == (None, False)


def test_final_bill_detected_from_bills_only() -> None:
    """No contracts: the change of supplier between two bills marks a final bill."""
    first = {"id": "1", "start_date": "2024-10-01", "end_date": "2025-07-30", "provider": "Supplier A"}
    second = {"id": "2", "start_date": "2025-07-31", "end_date": "2025-09-30", "provider": "Supplier B"}
    bills = [first, second]
    assert suggest_bill_kind(first, bills, []) == "final"
    assert suggest_bill_kind(second, bills, []) == "interim"
    # same supplier (spelling ignored): no final bill (303 days: annual bill)
    same = {**second, "provider": "supplier a"}
    assert suggest_bill_kind(first, [first, same], []) == "annual"
    # without any supplier nothing can be detected
    unknown = [{**first, "provider": None}, {**second, "provider": None}]
    assert suggest_bill_kind(unknown[0], unknown, []) == "annual"


def test_final_bill_detected_with_derived_supplier() -> None:
    """First bill without supplier (derived from contract A), next bill of supplier B."""
    first = {"id": "1", "start_date": "2024-04-01", "end_date": "2025-03-31"}
    second = {"id": "2", "start_date": "2025-04-01", "end_date": "2026-03-31", "provider": "Supplier B"}
    assert suggest_bill_kind(first, [first, second], [A]) == "final"


# ------------------------------------------------------------ Home Assistant


@pytest.fixture
def frozen(freezer: FrozenDateTimeFactory) -> None:
    freezer.move_to("2026-01-15 12:00:00+00:00")


@pytest.fixture
async def ws(hass: HomeAssistant, frozen, hass_ws_client, enable_custom_integrations):
    assert await async_setup_component(hass, "http", {})
    entry = MockConfigEntry(domain=DOMAIN, options={"show_panel": False})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)

    async def call(msg_type: str, **data):
        await client.send_json_auto_id({"type": f"{DOMAIN}/{msg_type}", **data})
        return await client.receive_json()

    return call


async def _meter(ws) -> str:
    """Electricity meter with exactly 5 kWh per day (monthly readings)."""
    meter = (await ws("meter/save", name="Power", meter_type="electricity", unit="kWh", profile="flat"))[
        "result"
    ]
    start, end = date(2024, 8, 1), date(2025, 12, 1)
    readings = []
    day = start
    while day <= end:
        readings.append({"date": day.isoformat(), "value": 1000 + 5 * (day - start).days})
        day += timedelta(days=30)
    assert (await ws("reading/import", meter_id=meter["id"], readings=readings))["success"]
    return meter["id"]


async def test_supplier_of_bills_and_partial_coverage(hass: HomeAssistant, ws) -> None:
    """Bill without supplier (derived) + final bill with supplier; contract only from 01.09."""
    meter_id = await _meter(ws)
    msg = await ws(
        "contract/save",
        meter_id=meter_id,
        provider="Supplier B",
        start_date="2025-09-01",
        unit_price=0.3,
        base_price=10,
        advance_payment=50,
    )
    assert msg["success"], msg
    annual = await ws(
        "bill/save",
        meter_id=meter_id,
        start_date="2024-10-01",
        end_date="2025-08-31",
        consumption=1675,
        total_cost=600.0,
        advances_paid=550.0,
        provider="Supplier A",
    )
    assert annual["success"], annual
    assert annual["result"]["provider"] == "Supplier A"
    second = await ws(
        "bill/save",
        meter_id=meter_id,
        start_date="2025-09-01",
        end_date="2025-09-30",
        consumption=150,
        total_cost=55.0,
        advances_paid=50.0,
        provider="  ",
    )
    assert second["success"], second
    # empty supplier is stored as None
    assert second["result"]["provider"] is None

    data = (await ws("billing", meter_id=meter_id))["result"]
    details = {d["bill"]["id"]: d for d in data["bills"]}
    first = details[annual["result"]["id"]]
    assert (first["provider"], first["provider_derived"]) == ("Supplier A", False)
    # change of supplier A -> B (contract and second bill): final bill
    assert first["kind"] == "final"
    # no tariff for the annual bill: no cost comparison
    assert first["comparison"]["cost_coverage"] == 0
    assert first["comparison"]["total_cost"] is None
    derived = details[second["result"]["id"]]
    assert (derived["provider"], derived["provider_derived"]) == ("Supplier B", True)
    assert derived["comparison"]["total_cost"] is not None

    # billing year 2024/25: tariff only for 30 of 365 days -> no cost comparison
    index = next(p["index"] for p in data["periods"] if p["label"] == "2024/25")
    year = (await ws("billing", meter_id=meter_id, period_index=index))["result"]["year"]
    assert year["providers"] == ["Supplier A", "Supplier B"]
    assert 0 < year["comparison"]["cost_coverage"] < 0.99
    assert year["comparison"]["total_cost"] is None
    assert year["comparison"]["balance"] is None
    # advances only together with the costs
    assert year["comparison"]["advances"] is None
    assert year["comparison"]["consumption"] is not None

    await hass.async_block_till_done()
    state = hass.states.get("sensor.power_last_bill_refund_additional_payment")
    assert state.attributes["providers"] == ["Supplier A", "Supplier B"]
    assert [b["provider"] for b in state.attributes["bills"]] == ["Supplier A", "Supplier B"]
    assert state.attributes["deviation_cost"] is None
    assert state.attributes["forecast_balance"] is None

    # cost history: bills of the year with kind and supplier
    costs = (await ws("cost_history", meter_id=meter_id, mode="billing"))["result"]
    year = next(y for y in costs["meters"][0]["years"] if y["label"] == "2024/25")
    assert [(b["provider"], b["provider_derived"], b["kind"]) for b in year["bills"]] == [
        ("Supplier A", False, "final"),
        ("Supplier B", True, "interim"),
    ]

    # form check: supplier as it would be shown
    check = (
        await ws(
            "bill/check",
            meter_id=meter_id,
            start_date="2025-10-01",
            end_date="2025-12-01",
            consumption=300,
        )
    )["result"]
    assert (check["provider"], check["provider_derived"]) == ("Supplier B", True)
