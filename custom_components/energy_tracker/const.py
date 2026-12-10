"""Constants for Energy Tracker."""

from __future__ import annotations

DOMAIN = "energy_tracker"
NAME = "Energy Tracker"
VERSION = "0.7.4"

STORAGE_KEY = f"{DOMAIN}.data"
STORAGE_VERSION = 4

PANEL_URL_PATH = "energy-tracker"
PANEL_COMPONENT = "energy-tracker-panel"
PANEL_ICON = "mdi:meter-electric-outline"
STATIC_URL = f"/{DOMAIN}_static"

CONF_SHOW_PANEL = "show_panel"
CONF_PANEL_TITLE = "panel_title"
CONF_AI_TASK_ENTITY = "ai_task_entity"
CONF_REMINDER_ENABLED = "reminder_enabled"
CONF_REMINDER_DAYS = "reminder_days"
CONF_REMINDER_REPEAT = "reminder_repeat_days"
CONF_REMINDER_TIME = "reminder_time"
CONF_NOTIFY_TARGET = "notify_target"
# who may record readings: admins | all | selected (+ list of user ids)
CONF_READING_PERMISSION = "reading_permission"
CONF_READING_USERS = "reading_users"
READING_PERMISSION_ADMINS = "admins"
READING_PERMISSION_ALL = "all"
READING_PERMISSION_SELECTED = "selected"
READING_PERMISSIONS = [READING_PERMISSION_ADMINS, READING_PERMISSION_ALL, READING_PERMISSION_SELECTED]
DEFAULT_REMINDER_DAYS = 8
DEFAULT_REMINDER_REPEAT = 3
DEFAULT_REMINDER_TIME = "18:00:00"
DATA_REMINDER = "energy_tracker_reminder"

METER_TYPES = ["electricity", "gas", "water", "heat", "oil", "other"]
PROFILES = ["auto", "flat", "heating", "electricity"]
UNITS = ["kWh", "MWh", "m³", "L"]

SIGNAL_DATA_UPDATED = f"{DOMAIN}_data_updated"
DATA_STATISTICS = f"{DOMAIN}_statistics"

SERVICE_ADD_READING = "add_reading"
ATTR_METER = "meter"
ATTR_VALUE = "value"
ATTR_DATE = "date"
ATTR_RESET = "reset"
ATTR_NOTE = "note"
