"""Tests for the device registry helper (new and old Home Assistant API)."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from custom_components.energy_tracker import devices
from custom_components.energy_tracker.const import DOMAIN


def test_prefers_async_get_device_by_identifier() -> None:
    """Newer Home Assistant: lookup by identifier and config entry."""
    device = SimpleNamespace(id="d1", name="Gas")
    registry = MagicMock(spec=["async_get_device_by_identifier", "async_get_device"])
    registry.async_get_device_by_identifier.return_value = device
    with patch.object(devices.dr, "async_get", return_value=registry):
        assert devices.meter_device(MagicMock(), "entry1", "m1") is device
    registry.async_get_device_by_identifier.assert_called_once_with((DOMAIN, "m1"), "entry1")
    registry.async_get_device.assert_not_called()


def test_falls_back_to_async_get_device() -> None:
    """Older Home Assistant without the new method."""
    device = SimpleNamespace(id="d1", name="Gas")
    registry = MagicMock(spec=["async_get_device", "async_update_device", "async_remove_device"])
    registry.async_get_device.return_value = device
    with patch.object(devices.dr, "async_get", return_value=registry):
        assert devices.meter_device(MagicMock(), "entry1", "m1") is device
        devices.update_meter_device_name(MagicMock(), "entry1", "m1", "Erdgas")
        devices.remove_meter_device(MagicMock(), "entry1", "m1")
    registry.async_get_device.assert_called_with(identifiers={(DOMAIN, "m1")})
    registry.async_update_device.assert_called_once_with("d1", name="Erdgas")
    registry.async_remove_device.assert_called_once_with("d1")
