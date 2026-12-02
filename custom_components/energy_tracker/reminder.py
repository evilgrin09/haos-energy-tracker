"""Reminder to read the meters.

Once a day at the configured time every meter is checked: if its last
reading (any source, also from photos or bills) is older than the configured
number of days, it is due.  All due meters are listed in one persistent
notification with a link to the panel, optionally also as push message.
A meter is reminded again only after the configured repeat interval.  A new
reading updates or removes the notification immediately.  When a meter was
last reminded is stored, so a restart does not send a second message.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import date, datetime
import logging
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_NOTIFY_TARGET,
    CONF_REMINDER_DAYS,
    CONF_REMINDER_ENABLED,
    CONF_REMINDER_REPEAT,
    CONF_REMINDER_TIME,
    DEFAULT_REMINDER_DAYS,
    DEFAULT_REMINDER_REPEAT,
    DEFAULT_REMINDER_TIME,
    DOMAIN,
    PANEL_URL_PATH,
    SIGNAL_DATA_UPDATED,
)
from .store import TrackerStore

_LOGGER = logging.getLogger(__name__)

NOTIFICATION_ID = f"{DOMAIN}_reading_due"
STATE_KEY = f"{DOMAIN}.reminder"
STATE_VERSION = 1
PANEL_PATH = f"/{PANEL_URL_PATH}"
TARGET_SERVICE = "service:"
TARGET_ENTITY = "entity:"

# --------------------------------------------------------------- pure logic


def reading_due(readings: Iterable[dict[str, Any]], today: date, days: int) -> dict[str, Any]:
    """Whether a meter has to be read.

    Due if the last reading is more than ``days`` days ago (or there is none).
    """
    dates = [str(r["date"])[:10] for r in readings]
    if not dates:
        return {"due": True, "days_since": None, "last_reading": None}
    last = max(dates)
    days_since = (today - date.fromisoformat(last)).days
    return {"due": days_since > days, "days_since": days_since, "last_reading": last}


def meters_to_remind(due_ids: Iterable[str], reminded: dict[str, str], today: date, repeat_days: int) -> bool:
    """True if at least one due meter was never reminded or not for ``repeat_days`` days."""
    for meter_id in due_ids:
        last = reminded.get(meter_id)
        if last is None or (today - date.fromisoformat(last)).days >= repeat_days:
            return True
    return False


def notification_text(entries: list[tuple[str, int | None]], german: bool) -> tuple[str, str]:
    """Title and message of the notification for (meter name, days since last reading)."""

    def item(name: str, days: int | None) -> str:
        if days is None:
            return f"{name} ({'noch keine Ablesung' if german else 'no reading yet'})"
        if german:
            return f"{name} (seit {days} {'Tag' if days == 1 else 'Tagen'})"
        return f"{name} ({days} {'day' if days == 1 else 'days'} ago)"

    listing = ", ".join(item(name, days) for name, days in entries)
    if german:
        return (
            "Zählerstände ablesen",
            f"Zählerstände ablesen: {listing}\n\n[Zum Energy Tracker]({PANEL_PATH})",
        )
    return "Read your meters", f"Read your meters: {listing}\n\n[Open Energy Tracker]({PANEL_PATH})"


def reminder_options(options: dict[str, Any]) -> dict[str, Any]:
    """Options with defaults."""
    return {
        "enabled": bool(options.get(CONF_REMINDER_ENABLED, True)),
        "days": int(options.get(CONF_REMINDER_DAYS, DEFAULT_REMINDER_DAYS)),
        "repeat": max(1, int(options.get(CONF_REMINDER_REPEAT, DEFAULT_REMINDER_REPEAT))),
        "time": str(options.get(CONF_REMINDER_TIME) or DEFAULT_REMINDER_TIME),
        "target": options.get(CONF_NOTIFY_TARGET) or None,
    }


# ----------------------------------------------------------- Home Assistant


class ReminderManager:
    """Checks the meters daily and keeps the notification up to date."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, store: TrackerStore) -> None:
        """Initialize the manager."""
        self.hass = hass
        self.entry = entry
        self.store = store
        self.options = reminder_options(dict(entry.options))
        self._state_store: Store[dict[str, Any]] = Store(hass, STATE_VERSION, STATE_KEY)
        # meter id -> date of the last reminder; meters in the notification
        self.reminded: dict[str, str] = {}
        self.shown: list[str] = []
        self._unsubscribe: list[Callable[[], None]] = []

    @property
    def _german(self) -> bool:
        return self.hass.config.language.startswith("de")

    def due_info(self, today: date | None = None) -> dict[str, dict[str, Any]]:
        """Due state of all meters."""
        today = today or dt_util.now().date()
        return {
            meter_id: reading_due(self.store.meter_readings(meter_id), today, self.options["days"])
            for meter_id in self.store.meters
        }

    async def async_setup(self) -> None:
        """Load the state, schedule the daily check and restore the notification."""
        data = await self._state_store.async_load() or {}
        self.reminded = dict(data.get("reminded", {}))
        self.shown = list(data.get("shown", []))
        hour, minute, *_ = (int(part) for part in self.options["time"].split(":"))
        self._unsubscribe.append(
            async_track_time_change(self.hass, self._async_time, hour=hour, minute=minute, second=0)
        )
        self._unsubscribe.append(
            async_dispatcher_connect(self.hass, SIGNAL_DATA_UPDATED, self._async_data_changed)
        )
        # notifications do not survive a restart: show it again, but without push
        await self.async_refresh()

    @callback
    def async_unload(self) -> None:
        """Stop listening."""
        while self._unsubscribe:
            self._unsubscribe.pop()()

    async def _async_time(self, _now: datetime) -> None:
        await self.async_check()

    @callback
    def _async_data_changed(self) -> None:
        self.hass.async_create_task(self.async_refresh(), eager_start=True)

    async def async_check(self, today: date | None = None) -> bool:
        """Daily check.  Returns True if a reminder was sent."""
        today = today or dt_util.now().date()
        info = self.due_info(today)
        self._forget_not_due(info)
        due_ids = [meter_id for meter_id, item in info.items() if item["due"]]
        if not self.options["enabled"] or not due_ids:
            await self.async_refresh(today)
            return False
        if not meters_to_remind(due_ids, self.reminded, today, self.options["repeat"]):
            await self.async_refresh(today)
            return False
        for meter_id in due_ids:
            self.reminded[meter_id] = today.isoformat()
        self.shown = due_ids
        await self._async_save()
        title, message = self._show(info)
        await self._async_push(title, message)
        return True

    async def async_refresh(self, today: date | None = None) -> None:
        """Update the notification after a change (no push)."""
        info = self.due_info(today)
        changed = self._forget_not_due(info)
        if not self.options["enabled"]:
            self.shown = []
        self._show(info)
        if changed:
            await self._async_save()

    def _forget_not_due(self, info: dict[str, dict[str, Any]]) -> bool:
        """Meters read in the meantime (or deleted) leave the reminder."""
        reminded = {m: d for m, d in self.reminded.items() if info.get(m, {}).get("due")}
        shown = [m for m in self.shown if info.get(m, {}).get("due")]
        changed = reminded != self.reminded or shown != self.shown
        self.reminded, self.shown = reminded, shown
        return changed

    def _show(self, info: dict[str, dict[str, Any]]) -> tuple[str, str]:
        """Create, update or dismiss the persistent notification."""
        if not self.shown:
            persistent_notification.async_dismiss(self.hass, NOTIFICATION_ID)
            return "", ""
        entries = [
            (str(self.store.meters[m].get("name") or m), info[m]["days_since"])
            for m in sorted(self.shown, key=lambda m: str(self.store.meters[m].get("name", "")).lower())
        ]
        title, message = notification_text(entries, self._german)
        persistent_notification.async_create(self.hass, message, title, NOTIFICATION_ID)
        return title, message

    async def _async_push(self, title: str, message: str) -> None:
        """Short push message to the configured notify target."""
        target = self.options["target"]
        if not target:
            return
        text = message.split("\n\n", 1)[0]
        try:
            if target.startswith(TARGET_ENTITY):
                await self.hass.services.async_call(
                    "notify",
                    "send_message",
                    {"entity_id": target.removeprefix(TARGET_ENTITY), "title": title, "message": text},
                    blocking=True,
                )
            else:
                service = target.removeprefix(TARGET_SERVICE).removeprefix("notify.")
                await self.hass.services.async_call(
                    "notify",
                    service,
                    {
                        "title": title,
                        "message": text,
                        # iOS uses "url", Android "clickAction"
                        "data": {"url": PANEL_PATH, "clickAction": PANEL_PATH},
                    },
                    blocking=True,
                )
        except Exception as err:
            _LOGGER.warning("Could not send the reading reminder to %s: %s", target, err)

    async def _async_save(self) -> None:
        await self._state_store.async_save({"reminded": self.reminded, "shown": self.shown})


def notify_targets(hass: HomeAssistant) -> list[dict[str, str]]:
    """Available notify actions and entities for the options flow."""
    options = [
        {"value": f"{TARGET_SERVICE}notify.{service}", "label": f"notify.{service}"}
        for service in sorted(hass.services.async_services().get("notify", {}))
        if service not in ("send_message", "persistent_notification")
    ]
    options.extend(
        {"value": f"{TARGET_ENTITY}{entity_id}", "label": entity_id}
        for entity_id in sorted(hass.states.async_entity_ids("notify"))
    )
    return options
