"""Device registry helpers (one device per meter)."""

from __future__ import annotations

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN


@callback
def meter_device(hass: HomeAssistant, config_entry_id: str, meter_id: str) -> dr.DeviceEntry | None:
    """Return the device of a meter.

    Home Assistant replaces ``async_get_device(identifiers=...)`` (removed in
    2027.8) by ``async_get_device_by_identifier(identifier, config_entry_id)``.
    The new method is used where available, the old one in older versions.
    """
    dev_reg = dr.async_get(hass)
    identifier = (DOMAIN, meter_id)
    if (by_identifier := getattr(dev_reg, "async_get_device_by_identifier", None)) is not None:
        return by_identifier(identifier, config_entry_id)
    return dev_reg.async_get_device(identifiers={identifier})


@callback
def update_meter_device_name(
    hass: HomeAssistant, config_entry_id: str, meter_id: str, name: str | None
) -> None:
    """Follow a renamed meter (the user's own device name stays untouched)."""
    device = meter_device(hass, config_entry_id, meter_id)
    if device and name and device.name != name:
        dr.async_get(hass).async_update_device(device.id, name=name)


@callback
def remove_meter_device(hass: HomeAssistant, config_entry_id: str, meter_id: str) -> None:
    """Remove the device of a deleted meter (with all its entities)."""
    if device := meter_device(hass, config_entry_id, meter_id):
        dr.async_get(hass).async_remove_device(device.id)
