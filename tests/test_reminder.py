"""Tests for the reading reminder and the "reading due" binary sensor."""

from datetime import date

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.persistent_notification import _async_get_or_create_notifications
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.energy_tracker.const import DATA_REMINDER, DOMAIN
from custom_components.energy_tracker.reminder import (
    NOTIFICATION_ID,
    STATE_KEY,
    meters_to_remind,
    notification_text,
    reading_due,
)

OPTIONS = {
    "show_panel": False,
    "reminder_enabled": True,
    "reminder_days": 8,
    "reminder_repeat_days": 3,
    "reminder_time": "18:00:00",
    "notify_target": "service:notify.test_phone",
}


# --------------------------------------------------------------- pure logic


def test_reading_due_threshold() -> None:
    """Due when the last reading is older than the set number of days."""
    today = date(2026, 12, 10)
    assert reading_due([{"date": "2026-12-02"}], today, 8) == {
        "due": False,
        "days_since": 8,
        "last_reading": "2026-12-02",
    }
    assert reading_due([{"date": "2026-12-01"}, {"date": "2026-11-01"}], today, 8)["due"] is True
    assert reading_due([], today, 8) == {"due": True, "days_since": None, "last_reading": None}


def test_repeat_interval() -> None:
    """A due meter is reminded again only after the repeat interval."""
    today = date(2026, 12, 10)
    assert meters_to_remind(["a"], {}, today, 3) is True
    assert meters_to_remind(["a"], {"a": "2026-12-09"}, today, 3) is False
    assert meters_to_remind(["a"], {"a": "2026-12-07"}, today, 3) is True
    # a newly due meter is reminded even if another one was reminded yesterday
    assert meters_to_remind(["a", "b"], {"a": "2026-12-09"}, today, 3) is True
    assert meters_to_remind([], {}, today, 3) is False


def test_notification_text() -> None:
    """One text for all due meters with a link to the panel."""
    title, message = notification_text([("Gas", 9), ("Wasser", 1), ("Neu", None)], True)
    assert title == "Zählerstände ablesen"
    assert message.startswith(
        "Zählerstände ablesen: Gas (seit 9 Tagen), Wasser (seit 1 Tag), Neu (noch keine Ablesung)"
    )
    assert "(/energy-tracker)" in message
    assert notification_text([("Gas", 9)], False)[1].startswith("Read your meters: Gas (9 days ago)")


# -------------------------------------------------------------- integration


@pytest.fixture
def frozen(freezer: FrozenDateTimeFactory) -> FrozenDateTimeFactory:
    """10.12.2026, 12:00 local time (UTC)."""
    freezer.move_to("2026-12-10 12:00:00+00:00")
    return freezer


async def _setup(hass: HomeAssistant, options: dict | None = None) -> MockConfigEntry:
    await hass.config.async_set_time_zone("UTC")
    hass.config.language = "de"
    assert await async_setup_component(hass, "http", {})
    entry = MockConfigEntry(domain=DOMAIN, options=options or OPTIONS)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _meters(hass: HomeAssistant) -> tuple[dict, dict]:
    store = hass.data[DOMAIN]
    gas = store.save_meter({"name": "Gas", "type": "gas", "unit": "m³"})
    water = store.save_meter({"name": "Wasser", "type": "water", "unit": "m³"})
    store.save_reading({"meter_id": gas["id"], "date": "2026-12-01", "value": 100})
    store.save_reading({"meter_id": water["id"], "date": "2026-12-01", "value": 50})
    return gas, water


def _notification(hass: HomeAssistant) -> str | None:
    item = _async_get_or_create_notifications(hass).get(NOTIFICATION_ID)
    return item["message"] if item else None


async def test_due_meters_are_reminded(
    hass: HomeAssistant, enable_custom_integrations, frozen: FrozenDateTimeFactory
) -> None:
    """At 18:00 one notification for all due meters plus a push message."""
    calls = async_mock_service(hass, "notify", "test_phone")
    await _setup(hass)
    gas, _water = _meters(hass)
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.gas_ablesung_fallig")
    assert state.state == "on"
    assert state.attributes["days_since_last_reading"] == 9
    assert state.attributes["last_reading"] == "2026-12-01"

    frozen.move_to("2026-12-10 18:00:00+00:00")
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()

    message = _notification(hass)
    assert message.startswith("Zählerstände ablesen: Gas (seit 9 Tagen), Wasser (seit 9 Tagen)")
    assert len(calls) == 1
    assert calls[0].data["data"] == {"url": "/energy-tracker", "clickAction": "/energy-tracker"}
    assert calls[0].data["message"].startswith("Zählerstände ablesen: Gas")

    # not due yet: 8 days
    store = hass.data[DOMAIN]
    store.save_reading({"meter_id": gas["id"], "date": "2026-12-02", "value": 101})
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.gas_ablesung_fallig").state == "off"
    assert _notification(hass).startswith("Zählerstände ablesen: Wasser (seit 9 Tagen)")


async def test_repeat_and_removal(
    hass: HomeAssistant, enable_custom_integrations, frozen: FrozenDateTimeFactory
) -> None:
    """No daily repetition; a new reading removes the notification."""
    calls = async_mock_service(hass, "notify", "test_phone")
    await _setup(hass)
    gas, water = _meters(hass)
    reminder = hass.data[DATA_REMINDER]

    assert await reminder.async_check(date(2026, 12, 10)) is True
    assert await reminder.async_check(date(2026, 12, 11)) is False
    assert await reminder.async_check(date(2026, 12, 12)) is False
    assert len(calls) == 1
    assert await reminder.async_check(date(2026, 12, 13)) is True
    assert len(calls) == 2

    store = hass.data[DOMAIN]
    store.save_reading({"meter_id": gas["id"], "date": "2026-12-10", "value": 110})
    await hass.async_block_till_done()
    assert "Gas" not in _notification(hass)
    assert gas["id"] not in reminder.reminded
    store.save_reading({"meter_id": water["id"], "date": "2026-12-10", "value": 55})
    await hass.async_block_till_done()
    assert _notification(hass) is None
    assert reminder.reminded == {}
    assert reminder.shown == []
    assert len(calls) == 2  # updating the notification sends no push


async def test_restart_sends_no_second_message(
    hass: HomeAssistant, enable_custom_integrations, frozen: FrozenDateTimeFactory, hass_storage
) -> None:
    """The time of the last reminder survives a restart."""
    calls = async_mock_service(hass, "notify", "test_phone")
    entry = await _setup(hass)
    _meters(hass)
    assert await hass.data[DATA_REMINDER].async_check(date(2026, 12, 10)) is True
    assert hass_storage[STATE_KEY]["data"]["shown"]

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    # the notification is restored without push
    assert _notification(hass).startswith("Zählerstände ablesen: Gas")
    assert await hass.data[DATA_REMINDER].async_check(date(2026, 12, 10)) is False
    assert len(calls) == 1


async def test_reminder_disabled(
    hass: HomeAssistant, enable_custom_integrations, frozen: FrozenDateTimeFactory
) -> None:
    """Without reminder no notification, the binary sensor still works."""
    calls = async_mock_service(hass, "notify", "test_phone")
    await _setup(hass, {**OPTIONS, "reminder_enabled": False})
    _meters(hass)
    await hass.async_block_till_done()
    assert await hass.data[DATA_REMINDER].async_check(date(2026, 12, 10)) is False
    assert _notification(hass) is None
    assert calls == []
    assert hass.states.get("binary_sensor.wasser_ablesung_fallig").state == "on"


async def test_notify_entity_and_failing_push(
    hass: HomeAssistant, enable_custom_integrations, frozen: FrozenDateTimeFactory
) -> None:
    """A notify entity gets notify.send_message; a failing push is only logged."""
    calls = async_mock_service(hass, "notify", "send_message")
    await _setup(hass, {**OPTIONS, "notify_target": "entity:notify.phone"})
    _meters(hass)
    assert await hass.data[DATA_REMINDER].async_check(date(2026, 12, 10)) is True
    assert calls[0].data["entity_id"] == "notify.phone"
    assert _notification(hass) is not None


async def test_options_flow_offers_notify_targets(
    hass: HomeAssistant, enable_custom_integrations, frozen: FrozenDateTimeFactory
) -> None:
    """The options flow lists the notify actions."""
    async_mock_service(hass, "notify", "mobile_app_pixel")
    entry = await _setup(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    schema = result["data_schema"].schema
    target = next(key for key in schema if str(key) == "notify_target")
    options = schema[target].config["options"]
    assert {"value": "service:notify.mobile_app_pixel", "label": "notify.mobile_app_pixel"} in options
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "show_panel": False,
            "panel_title": "Energie",
            "reminder_enabled": True,
            "reminder_days": 10.0,
            "reminder_repeat_days": 2.0,
            "reminder_time": "07:30:00",
            "notify_target": "service:notify.mobile_app_pixel",
        },
    )
    assert result["type"] == "create_entry"
    assert entry.options["reminder_days"] == 10
    assert entry.options["reminder_repeat_days"] == 2
