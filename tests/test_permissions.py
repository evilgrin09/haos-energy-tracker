"""Tests for 0.7.4: recording readings without admin rights.

All data is synthetic.
"""

from __future__ import annotations

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.energy_tracker.const import DOMAIN
from custom_components.energy_tracker.permissions import can_record_readings

PHOTO_ID = "a" * 32 + ".jpg"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    return


@pytest.fixture
async def entry(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> MockConfigEntry:
    freezer.move_to("2025-07-01 12:00:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    assert await async_setup_component(hass, "http", {})
    entry = MockConfigEntry(domain=DOMAIN, options={"show_panel": False})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _ws(client, msg_type: str, **data):
    await client.send_json_auto_id({"type": f"{DOMAIN}/{msg_type}", **data})
    return await client.receive_json()


async def _set_permission(hass: HomeAssistant, entry: MockConfigEntry, mode: str, users=None) -> None:
    options = {**entry.options, "reading_permission": mode}
    if users is not None:
        options["reading_users"] = users
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()


@pytest.fixture
async def setup(hass: HomeAssistant, entry, hass_ws_client, hass_read_only_access_token: str):
    """Admin client, meter with one reading, and a client of a user without admin rights."""
    admin = await hass_ws_client(hass)
    meter_id = (await _ws(admin, "meter/save", name="Strom", meter_type="electricity", unit="kWh"))["result"][
        "id"
    ]
    reading = (await _ws(admin, "reading/save", meter_id=meter_id, date="2025-01-01", value=100))["result"]
    token = hass.auth.async_validate_access_token(hass_read_only_access_token)
    user = token.user
    assert not user.is_admin
    return {
        "admin": admin,
        "meter_id": meter_id,
        "reading": reading,
        "user": user,
        "token": hass_read_only_access_token,
    }


async def test_can_record_readings_modes(
    hass: HomeAssistant, entry, hass_admin_user, hass_read_only_user
) -> None:
    """admins (default) / all / selected; admins always, system users never."""
    user = hass_read_only_user
    assert can_record_readings(hass, hass_admin_user, {}) is True
    assert can_record_readings(hass, user, {}) is False
    assert can_record_readings(hass, user, {"reading_permission": "admins"}) is False
    assert can_record_readings(hass, user, {"reading_permission": "all"}) is True
    assert (
        can_record_readings(hass, user, {"reading_permission": "selected", "reading_users": [user.id]})
        is True
    )
    assert (
        can_record_readings(hass, user, {"reading_permission": "selected", "reading_users": ["other"]})
        is False
    )
    assert can_record_readings(hass, user, {"reading_permission": "selected"}) is False
    assert can_record_readings(hass, hass_admin_user, {"reading_permission": "selected"}) is True
    assert can_record_readings(hass, None, {"reading_permission": "all"}) is False
    system = await hass.auth.async_create_system_user("Supervisor")
    assert can_record_readings(hass, system, {"reading_permission": "all"}) is False
    # without options: the options of the config entry
    assert can_record_readings(hass, user) is False
    hass.config_entries.async_update_entry(entry, options={**entry.options, "reading_permission": "all"})
    assert can_record_readings(hass, user) is True


async def test_default_only_admins(hass: HomeAssistant, setup, hass_ws_client) -> None:
    """Default (admins): a user without admin rights cannot record readings."""
    client = await hass_ws_client(hass, setup["token"])
    msg = await _ws(client, "reading/save", meter_id=setup["meter_id"], date="2025-02-01", value=110)
    assert msg["error"]["code"] == "unauthorized"
    msg = await _ws(
        client,
        "reading/save_batch",
        readings=[{"meter_id": setup["meter_id"], "date": "2025-02-01", "value": 110}],
    )
    assert msg["error"]["code"] == "unauthorized"
    msg = await _ws(client, "photo/discard", photo_id=PHOTO_ID)
    assert msg["error"]["code"] == "unauthorized"
    perms = (await _ws(client, "permissions"))["result"]
    assert perms["is_admin"] is False
    assert perms["can_record_readings"] is False
    assert perms["reading_permission"] == "admins"
    perms = (await _ws(setup["admin"], "permissions"))["result"]
    assert perms["is_admin"] is True
    assert perms["can_record_readings"] is True


@pytest.mark.parametrize("mode", ["all", "selected"])
async def test_allowed_and_forbidden_commands(
    hass: HomeAssistant, entry, setup, hass_ws_client, mode
) -> None:
    """With the right, only new readings may be recorded; everything else stays admin only."""
    user = setup["user"]
    await _set_permission(hass, entry, mode, [user.id] if mode == "selected" else None)
    client = await hass_ws_client(hass, setup["token"])
    meter_id = setup["meter_id"]

    perms = (await _ws(client, "permissions"))["result"]
    assert perms == {
        "user_id": user.id,
        "is_admin": False,
        "can_record_readings": True,
        "reading_permission": mode,
        "users": perms["users"],
    }

    # allowed: new reading, batch of new readings, discarding an unused photo
    msg = await _ws(client, "reading/save", meter_id=meter_id, date="2025-02-01", value=110)
    assert msg["success"], msg
    assert msg["result"]["created_by"] == user.id
    msg = await _ws(
        client, "reading/save_batch", readings=[{"meter_id": meter_id, "date": "2025-03-01", "value": 120}]
    )
    assert msg["success"], msg
    assert msg["result"]["saved"] == 1
    assert msg["result"]["results"][0]["reading"]["created_by"] == user.id
    msg = await _ws(client, "photo/discard", photo_id=PHOTO_ID)
    assert msg["success"], msg
    for msg_type, data in (("data", {}), ("overview", {}), ("billing", {"meter_id": meter_id})):
        assert (await _ws(client, msg_type, **data))["success"], msg_type

    # forbidden: change or delete readings, meters, contracts, bills, import
    reading_id = setup["reading"]["id"]
    for msg_type, data in (
        ("reading/save", {"reading_id": reading_id, "value": 101}),
        ("reading/delete", {"reading_id": reading_id}),
        ("reading/import", {"meter_id": meter_id, "readings": [{"date": "2025-04-01", "value": 130}]}),
        ("import/preview", {"text": "2025-04-01;130"}),
        ("import/commit", {"text": "2025-04-01;130", "meter_id": meter_id}),
        ("meter/save", {"name": "X", "meter_type": "gas", "unit": "m³"}),
        ("meter/save", {"meter_id": meter_id, "name": "Y"}),
        ("meter/delete", {"meter_id": meter_id}),
        ("contract/save", {"meter_id": meter_id, "start_date": "2025-01-01"}),
        ("contract/delete", {"contract_id": "x"}),
        ("bill/save", {"meter_id": meter_id, "start_date": "2025-01-01", "end_date": "2025-06-30"}),
        ("bill/delete", {"bill_id": "x"}),
    ):
        msg = await _ws(client, msg_type, **data)
        assert not msg["success"], msg_type
        assert msg["error"]["code"] == "unauthorized", (msg_type, msg)
    store = hass.data[DOMAIN]
    assert store.readings[reading_id]["value"] == 100
    assert len(store.meters) == 1
    assert not store.contracts
    assert not store.bills

    # an existing reading cannot be replaced by save_batch
    msg = await _ws(
        client,
        "reading/save_batch",
        readings=[
            {"meter_id": meter_id, "date": "2025-01-01", "value": 105, "replace_reading_id": reading_id}
        ],
    )
    assert msg["success"], msg
    result = msg["result"]["results"][0]
    assert result["status"] == "error"
    assert result["code"] == "already_exists"
    assert "administrators" in result["message"]
    assert store.readings[reading_id]["value"] == 100
    # the admin may replace it
    msg = await _ws(
        setup["admin"],
        "reading/save_batch",
        readings=[
            {"meter_id": meter_id, "date": "2025-01-01", "value": 105, "replace_reading_id": reading_id}
        ],
    )
    assert msg["result"]["results"][0]["status"] == "replaced"
    assert store.readings[reading_id]["value"] == 105

    # names of the users who recorded readings
    perms = (await _ws(setup["admin"], "permissions"))["result"]
    assert perms["users"][user.id] == user.name


async def test_selected_other_user_not_allowed(hass: HomeAssistant, entry, setup, hass_ws_client) -> None:
    await _set_permission(hass, entry, "selected", ["someone-else"])
    client = await hass_ws_client(hass, setup["token"])
    msg = await _ws(client, "reading/save", meter_id=setup["meter_id"], date="2025-02-01", value=110)
    assert msg["error"]["code"] == "unauthorized"
    assert (await _ws(client, "permissions"))["result"]["can_record_readings"] is False


async def test_photo_endpoint_permission(hass: HomeAssistant, entry, setup, hass_client) -> None:
    """The photo upload follows the same right (checked before the image)."""
    http = await hass_client(setup["token"])
    url = f"/api/{DOMAIN}/recognize"
    resp = await http.post(url, data=b"x", headers={"Content-Type": "text/plain"})
    assert resp.status == 403
    assert (await resp.json())["code"] == "unauthorized"

    await _set_permission(hass, entry, "all")
    resp = await http.post(url, data=b"x", headers={"Content-Type": "text/plain"})
    # past the permission check: the request itself is rejected
    assert resp.status == 400
    assert (await resp.json())["code"] == "invalid_image"


async def test_admin_reading_has_created_by(hass: HomeAssistant, setup, hass_admin_user) -> None:
    assert setup["reading"]["created_by"] == hass_admin_user.id
