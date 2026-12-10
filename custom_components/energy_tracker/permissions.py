"""Who may record meter readings, also users without admin rights.

Admins may do everything.  Depending on the option ``reading_permission``
other users may only record new readings (manually or by photo); all other
changes stay reserved for admins.  Checked on the server for every command.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import wraps
from typing import Any

from homeassistant.auth.models import User
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from .const import (
    CONF_READING_PERMISSION,
    CONF_READING_USERS,
    DOMAIN,
    READING_PERMISSION_ADMINS,
    READING_PERMISSION_ALL,
    READING_PERMISSION_SELECTED,
)

MESSAGE_NOT_ALLOWED = "You are not allowed to record meter readings"


def entry_options(hass: HomeAssistant) -> Mapping[str, Any]:
    """Options of the (single) config entry."""
    entries = hass.config_entries.async_entries(DOMAIN)
    return entries[0].options if entries else {}


def reading_permission(options: Mapping[str, Any]) -> str:
    """Configured mode: admins (default), all or selected."""
    mode = options.get(CONF_READING_PERMISSION) or READING_PERMISSION_ADMINS
    if mode in (READING_PERMISSION_ALL, READING_PERMISSION_SELECTED):
        return mode
    return READING_PERMISSION_ADMINS


def can_record_readings(
    hass: HomeAssistant, user: User | None, options: Mapping[str, Any] | None = None
) -> bool:
    """True if the user may save new readings and upload photos."""
    if user is None or not user.is_active:
        return False
    if user.is_admin:
        return True
    if user.system_generated:
        return False
    opts = entry_options(hass) if options is None else options
    mode = reading_permission(opts)
    if mode == READING_PERMISSION_ALL:
        return True
    if mode == READING_PERMISSION_SELECTED:
        return user.id in (opts.get(CONF_READING_USERS) or [])
    return False


def require_reading_permission(func: Callable[..., Any]) -> Callable[..., Any]:
    """Websocket decorator: like require_admin, but for users allowed to record readings."""

    @wraps(func)
    def wrapper(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> Any:
        if not can_record_readings(hass, connection.user):
            connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED, MESSAGE_NOT_ALLOWED)
            return None
        return func(hass, connection, msg)

    return wrapper


async def async_selectable_users(hass: HomeAssistant) -> list[dict[str, str]]:
    """Users for the options (without system users), sorted by name."""
    users = [u for u in await hass.auth.async_get_users() if not u.system_generated and u.is_active]
    return sorted(
        ({"value": u.id, "label": (u.name or u.id) + (" (Admin)" if u.is_admin else "")} for u in users),
        key=lambda option: option["label"].lower(),
    )


async def async_user_names(hass: HomeAssistant, user_ids: set[str]) -> dict[str, str]:
    """Display names of users (unknown ids are left out)."""
    names: dict[str, str] = {}
    for user_id in user_ids:
        user = await hass.auth.async_get_user(user_id)
        if user is not None:
            names[user_id] = user.name or user_id
    return names
