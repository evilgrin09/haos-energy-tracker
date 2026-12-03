"""Tests for 0.7.2: units of bills, several bills per billing year, kind of a bill.

All numbers are synthetic.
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
    bill_conversion_factor,
    bill_plausibility,
    billing_forecast,
    bills_summary,
    combined_plausibility,
    compare_bill,
    meter_units_differ,
    suggest_bill_kind,
)
from custom_components.energy_tracker.const import DOMAIN
from custom_components.energy_tracker.costs import bill_days

FLAT = PROFILES["flat"]
TODAY = date(2026, 1, 15)
YEAR = (date(2025, 1, 1), date(2025, 12, 31))


def _gas_model(per_day: float = 2.0) -> ConsumptionModel:
    """Exactly ``per_day`` m³ on every day from 2024 to 2025."""
    start, end = date(2023, 12, 31), date(2026, 1, 10)
    return ConsumptionModel(
        [Reading(start, 1000.0), Reading(end, 1000.0 + per_day * (end - start).days)], FLAT
    )


def _own(model: ConsumptionModel | None = None, tariffs: list[Tariff] | None = None) -> dict:
    return billing_forecast(model or _gas_model(), tariffs or [], YEAR, TODAY)


GAS_TARIFF = Tariff("c", date(2024, 1, 1), None, unit_price=0.1, conversion_factor=10.0, provider="A")
NO_FACTOR_TARIFF = Tariff("c", date(2024, 1, 1), None, unit_price=0.1, provider="A")


# ------------------------------------------------------------ conversion factor


def test_units_differ() -> None:
    assert meter_units_differ({"type": "gas", "unit": "m³"}) is True
    assert meter_units_differ({"type": "water", "unit": "m³"}) is False
    assert meter_units_differ({"type": "heat", "unit": "m³"}, [GAS_TARIFF]) is True
    assert meter_units_differ({"type": "electricity", "unit": "kWh"}, [GAS_TARIFF]) is False


def test_bill_conversion_factor() -> None:
    """Bill factor wins, then the tariffs with a factor; never 1 for kWh vs. m³."""
    bill = {"start_date": "2025-01-01", "end_date": "2025-12-31"}
    assert bill_conversion_factor({**bill, "conversion_factor": 11.2}, [GAS_TARIFF], True) == 11.2
    assert bill_conversion_factor(bill, [GAS_TARIFF], True) == 10.0
    # a tariff without factor does not count
    assert bill_conversion_factor(bill, [NO_FACTOR_TARIFF], True) is None
    assert bill_conversion_factor(bill, [], True) is None
    # same unit: factor 1
    assert bill_conversion_factor(bill, [NO_FACTOR_TARIFF], False) == 1.0


def test_no_conversion_factor_no_check() -> None:
    """kWh on the bill, m³ on the meter and no factor anywhere: not checkable."""
    own = _own(tariffs=[NO_FACTOR_TARIFF])
    bill = {
        "start_date": "2025-01-01",
        "end_date": "2025-12-31",
        "consumption": 7300,
        "consumption_unit": "billing",
    }
    result = bill_plausibility(bill, own, [NO_FACTOR_TARIFF], units_differ=True)
    assert result["checked"] is False
    assert result["warning"] is False
    assert result["reason"] == "no_conversion_factor"
    assert result["bill"] is None
    assert compare_bill(bill, own, [NO_FACTOR_TARIFF], units_differ=True)["consumption"] is None
    # the cost distribution does not divide kWh by 1 either: own readings are used
    shares = bill_days(
        _gas_model(), [NO_FACTOR_TARIFF], [{**bill, "id": "b", "total_cost": 900.0}], TODAY, units_differ=True
    )
    assert sum(day.consumption for day in shares.values() if day.bill_id == "b") == pytest.approx(730)
    # with a factor on the bill the check works
    result = bill_plausibility(
        {**bill, "conversion_factor": 10.0}, own, [NO_FACTOR_TARIFF], units_differ=True
    )
    assert result["checked"] is True
    assert result["bill"] == pytest.approx(730)
    assert result["warning"] is False


# -------------------------------------------------------- mixed up units


def test_kwh_entered_as_cubic_metres_is_detected() -> None:
    """Consumption in kWh, unit "meter" (m³): +900 % -> hint to change the unit."""
    own = _own(tariffs=[GAS_TARIFF])  # 730 m³
    bill = {
        "start_date": "2025-01-01",
        "end_date": "2025-12-31",
        "consumption": 7700,
        "consumption_unit": "meter",
    }
    result = bill_plausibility(bill, own, [GAS_TARIFF], units_differ=True)
    assert result["reason"] == "unit_mismatch"
    assert result["suggest_unit"] == "billing"
    assert result["warning"] is False
    assert result["pct"] == pytest.approx((7700 - 730) / 730 * 100)
    # the other way round: m³ entered as kWh
    result = bill_plausibility(
        {**bill, "consumption": 760, "consumption_unit": "billing"}, own, [GAS_TARIFF], True
    )
    assert result["reason"] == "unit_mismatch"
    assert result["suggest_unit"] == "meter"
    # correct unit: no hint
    result = bill_plausibility(
        {**bill, "consumption": 7400, "consumption_unit": "billing"}, own, [GAS_TARIFF], True
    )
    assert result["reason"] is None
    assert result["warning"] is False
    # meter and billing unit are the same (electricity): an ordinary warning
    result = bill_plausibility({**bill, "consumption": 7700}, own, [GAS_TARIFF], units_differ=False)
    assert result["warning"] is True
    assert result["reason"] is None


def test_mixed_up_unit_detected_by_meter_readings_of_the_bill() -> None:
    """Without own readings: consumption ≈ (end - start) x factor -> billing unit."""
    sparse = ConsumptionModel([Reading(date(2025, 11, 1), 0.0), Reading(date(2025, 12, 31), 100.0)], FLAT)
    own = _own(sparse, [GAS_TARIFF])
    bill = {
        "start_date": "2025-01-01",
        "end_date": "2025-12-31",
        "consumption": 7350,
        "consumption_unit": "meter",
        "reading_start": 2000,
        "reading_end": 2730,
    }
    result = bill_plausibility(bill, own, [GAS_TARIFF], units_differ=True)
    assert result["reason"] == "unit_mismatch"
    assert result["suggest_unit"] == "billing"
    assert result["pct"] is None
    # fits the meter readings: no hint, and too few own readings for a check
    result = bill_plausibility({**bill, "consumption": 730}, own, [GAS_TARIFF], units_differ=True)
    assert result["reason"] == "insufficient_readings"
    assert result["checked"] is False


# ------------------------------------------------------ several bills


def test_combined_plausibility_and_summary() -> None:
    own = _own()  # 730 m³
    assert combined_plausibility([640.0, 90.0], own)["plausible"] is True
    assert combined_plausibility([640.0, 400.0], own)["plausible"] is False
    assert combined_plausibility([640.0, None], own) is None
    summary = bills_summary(
        [
            {"total_cost": 800.0, "advances_paid": 900.0},
            {"total_cost": 50.0, "advances_paid": None},
        ]
    )
    assert summary["count"] == 2
    assert summary["total_cost"] == pytest.approx(850)
    assert summary["result"] == pytest.approx(100)
    assert summary["result_incomplete"] is True
    assert summary["cost_incomplete"] is False


def test_suggest_bill_kind() -> None:
    old = Tariff("a", date(2024, 1, 1), date(2025, 9, 30), provider="Old supplier")
    new = Tariff("b", date(2025, 10, 1), None, provider="New supplier")
    annual = {"id": "1", "start_date": "2024-09-12", "end_date": "2025-09-11"}
    final = {"id": "2", "start_date": "2025-09-12", "end_date": "2025-09-30"}
    interim = {"id": "3", "start_date": "2025-07-31", "end_date": "2025-09-07"}
    bills = [annual, final]
    assert suggest_bill_kind(annual, bills, [old, new]) == "annual"
    assert suggest_bill_kind(final, bills, [old, new]) == "final"
    assert suggest_bill_kind(interim, [interim], [old]) == "interim"
    # without contracts only the length counts
    assert suggest_bill_kind(final, bills, []) == "interim"
    assert suggest_bill_kind(annual, bills, []) == "annual"


# ---------------------------------------------------------- integration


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


async def _gas_meter(ws, start: date, end: date) -> str:
    """Gas meter with exactly 2 m³ per day (monthly readings)."""
    meter = (await ws("meter/save", name="Gas", meter_type="gas", unit="m³", profile="flat"))["result"]
    readings = []
    day = start
    while day <= end:
        readings.append({"date": day.isoformat(), "value": 1000 + 2 * (day - start).days})
        day += timedelta(days=30)
    msg = await ws("reading/import", meter_id=meter["id"], readings=readings)
    assert msg["success"], msg
    return meter["id"]


async def test_annual_and_interim_bill_in_one_billing_year(hass: HomeAssistant, ws) -> None:
    """Annual bill 09.09.-30.07. + interim bill 31.07.-07.09.: one billing year 2024/25.

    The interim bill alone deviates strongly (estimated end reading), the sum fits.
    """
    meter_id = await _gas_meter(ws, date(2024, 8, 1), date(2025, 12, 1))
    await ws(
        "contract/save",
        meter_id=meter_id,
        provider="Supplier A",
        start_date="2024-09-09",
        unit_price=0.1,
        base_price=10,
        advance_payment=100,
        conversion_factor=10.0,
    )
    annual = await ws(
        "bill/save",
        meter_id=meter_id,
        start_date="2024-09-09",
        end_date="2025-07-30",
        consumption=572,  # own: 325 days x 2 = 650 m³ (-12 %)
        total_cost=800.0,
        advances_paid=1100.0,
    )
    assert annual["success"], annual
    assert annual["result"]["plausibility"]["warning"] is False
    interim = await ws(
        "bill/save",
        meter_id=meter_id,
        start_date="2025-07-31",
        end_date="2025-09-07",
        consumption=156,  # own: 39 days x 2 = 78 m³ (+100 %), together 728 = 728
        total_cost=150.0,
        advances_paid=200.0,
    )
    assert interim["success"], interim
    check = interim["result"]["plausibility"]
    assert check["warning"] is False
    assert check["combined"]["with"] == [annual["result"]["id"]]
    assert check["combined"]["bill"] == pytest.approx(728)
    assert check["combined"]["own"] == pytest.approx(728)

    msg = await ws("billing", meter_id=meter_id)
    data = msg["result"]
    index = next(p["index"] for p in data["periods"] if p["label"] == "2024/25")
    assert next(p for p in data["periods"] if p["index"] == index)["bill_count"] == 2
    data = (await ws("billing", meter_id=meter_id, period_index=index))["result"]
    year = data["year"]
    assert [d["kind"] for d in year["bills"]] == ["annual", "interim"]
    assert [d["year_label"] for d in year["bills"]] == ["2024/25", "2024/25"]
    assert year["summary"]["count"] == 2
    assert year["summary"]["total_cost"] == pytest.approx(950)
    assert year["result"] == pytest.approx(300 + 50)
    assert year["comparison"]["consumption"]["bill"] == pytest.approx(728)
    assert year["comparison"]["consumption"]["own"] == pytest.approx(728)
    assert year["comparison"]["plausibility"]["plausible"] is True
    # a payment was due in the interim period (payment day 9: 09.08.): advances compared
    interim_details = year["bills"][1]
    assert interim_details["comparison"]["advances"]["own"] == pytest.approx(100)

    # last finished billing year: the sum of both bills
    await hass.async_block_till_done()
    state = hass.states.get("sensor.gas_last_bill_refund_additional_payment")
    assert float(state.state) == pytest.approx(350)
    assert state.attributes["billing_year"] == "2024/25"
    assert state.attributes["bill_count"] == 2
    assert state.attributes["period_start"] == "2024-09-09"
    assert state.attributes["period_end"] == "2025-09-07"
    assert [b["result"] for b in state.attributes["bills"]] == [300, 50]

    # the kind can be set by hand
    msg = await ws("bill/save", bill_id=interim["result"]["id"], kind="final")
    assert msg["success"], msg
    data = (await ws("billing", meter_id=meter_id, period_index=index))["result"]
    assert [(d["kind"], d["kind_suggested"]) for d in data["year"]["bills"]][1] == ("final", "interim")


async def test_final_bill_after_annual_bill(hass: HomeAssistant, ws) -> None:
    """Final bill 12.09.-30.09. after an annual bill; change of supplier on 01.10."""
    meter_id = await _gas_meter(ws, date(2024, 8, 1), date(2025, 12, 1))
    for provider, start, end in (("Old", "2024-09-12", "2025-09-30"), ("New", "2025-10-01", None)):
        msg = await ws(
            "contract/save",
            meter_id=meter_id,
            provider=provider,
            start_date=start,
            end_date=end,
            unit_price=0.1,
            advance_payment=60,
            payment_day=1,
            conversion_factor=10.0,
        )
        assert msg["success"], msg
    await ws(
        "bill/save",
        meter_id=meter_id,
        start_date="2024-09-12",
        end_date="2025-09-11",
        consumption=7300,
        consumption_unit="billing",
        total_cost=700.0,
        advances_paid=720.0,
    )
    final = await ws(
        "bill/save",
        meter_id=meter_id,
        start_date="2025-09-12",
        end_date="2025-09-30",
        consumption=380,
        consumption_unit="billing",
        total_cost=40.0,
        advances_paid=0.0,
    )
    assert final["success"], final
    data = (await ws("billing", meter_id=meter_id))["result"]
    year = next(d for d in data["bills"] if d["bill"]["id"] == final["result"]["id"])
    assert year["kind"] == "final"
    assert year["year_label"] == "2024/25"
    # no payment was due between 12.09. and 30.09. (payment day 1): advances not compared
    assert year["comparison"]["advances"] is None
    assert year["comparison"]["plausibility"]["checked"] is True
    assert year["comparison"]["plausibility"]["bill"] == pytest.approx(38)


async def test_bill_check_before_saving(hass: HomeAssistant, ws) -> None:
    """The form checks the unit before the bill is saved; nothing is stored."""
    meter_id = await _gas_meter(ws, date(2024, 8, 1), date(2025, 12, 1))
    await ws(
        "contract/save", meter_id=meter_id, start_date="2024-01-01", unit_price=0.1, conversion_factor=10.0
    )
    msg = await ws(
        "bill/check",
        meter_id=meter_id,
        start_date="2024-10-01",
        end_date="2025-09-30",
        consumption=7300,
        consumption_unit="meter",
    )
    assert msg["success"], msg
    assert msg["result"]["plausibility"]["reason"] == "unit_mismatch"
    assert msg["result"]["plausibility"]["suggest_unit"] == "billing"
    assert msg["result"]["kind_suggested"] == "annual"
    assert hass.data[DOMAIN].bills == {}
    msg = await ws("bill/check", meter_id=meter_id, start_date="2025-09-30", end_date="2025-01-01")
    assert msg["error"]["code"] == "invalid_dates"


async def test_gas_values_are_stored(hass: HomeAssistant, ws) -> None:
    """Calorific value and z-number are kept as information with the factor."""
    meter = (await ws("meter/save", name="Gas", meter_type="gas", unit="m³"))["result"]
    msg = await ws(
        "contract/save",
        meter_id=meter["id"],
        start_date="2025-01-01",
        unit_price=0.1,
        conversion_factor=10.4,
        calorific_value=11.2,
        z_number=0.9286,
        price_changes=[
            {"date": "2025-06-01", "conversion_factor": 10.5, "calorific_value": 11.3, "z_number": 0.9292},
            {"date": "2025-09-01", "unit_price": 0.12},
        ],
    )
    assert msg["success"], msg
    contract = msg["result"]
    assert (contract["calorific_value"], contract["z_number"]) == (11.2, 0.9286)
    assert contract["price_changes"][0]["calorific_value"] == 11.3
    assert "calorific_value" not in contract["price_changes"][1]
    msg = await ws(
        "bill/save",
        meter_id=meter["id"],
        start_date="2025-01-01",
        end_date="2025-12-31",
        conversion_factor=10.4,
        calorific_value=11.2,
        z_number="",
        kind="",
    )
    assert msg["success"], msg
    assert msg["result"]["calorific_value"] == 11.2
    assert msg["result"]["z_number"] is None
    assert msg["result"]["kind"] is None
