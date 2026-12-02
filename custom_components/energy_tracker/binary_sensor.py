"""Binary sensor "reading due" per meter."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import EnergyTrackerConfigEntry
from .const import DOMAIN, NAME, SIGNAL_DATA_UPDATED
from .reminder import reading_due, reminder_options
from .store import TrackerStore


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EnergyTrackerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up one "reading due" binary sensor per meter."""
    store = entry.runtime_data
    days = reminder_options(dict(entry.options))["days"]
    entities: dict[str, ReadingDueSensor] = {}

    @callback
    def _sync() -> None:
        new = []
        for meter_id in store.meters:
            if meter_id in entities:
                entities[meter_id].async_refresh()
            else:
                entities[meter_id] = ReadingDueSensor(store, meter_id, days)
                new.append(entities[meter_id])
        for meter_id in [m for m in entities if m not in store.meters]:
            # the device with all its entities is removed by the sensor platform
            entity = entities.pop(meter_id)
            if entity.registry_entry is None:
                hass.async_create_task(entity.async_remove())
        if new:
            async_add_entities(new)

    _sync()
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_DATA_UPDATED, _sync))


class ReadingDueSensor(BinarySensorEntity):
    """On if the last reading of the meter is older than the reminder days."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "reading_due"

    def __init__(self, store: TrackerStore, meter_id: str, days: int) -> None:
        """Initialize the binary sensor."""
        self._store = store
        self._meter_id = meter_id
        self._days = days
        self._attr_unique_id = f"{meter_id}_reading_due"
        meter = store.meters[meter_id]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, meter_id)},
            name=meter.get("name"),
            manufacturer=NAME,
            model=meter.get("type"),
            entry_type=DeviceEntryType.SERVICE,
        )
        self._info: dict[str, Any] = {}
        self._calculate()

    def _calculate(self) -> None:
        readings = self._store.meter_readings(self._meter_id)
        self._info = reading_due(readings, dt_util.now().date(), self._days)

    @callback
    def async_refresh(self) -> None:
        """Recalculate after a change (and once a day)."""
        self._calculate()
        if self.hass is not None and self.entity_id:
            self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        """Return True if a reading is due."""
        return bool(self._info.get("due"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Days since the last reading and its date."""
        return {
            "days_since_last_reading": self._info.get("days_since"),
            "last_reading": self._info.get("last_reading"),
            "reminder_after_days": self._days,
        }
