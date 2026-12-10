"""Config flow for Energy Tracker."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector
import voluptuous as vol

from .const import (
    CONF_AI_TASK_ENTITY,
    CONF_NOTIFY_TARGET,
    CONF_PANEL_TITLE,
    CONF_READING_PERMISSION,
    CONF_READING_USERS,
    CONF_REMINDER_DAYS,
    CONF_REMINDER_ENABLED,
    CONF_REMINDER_REPEAT,
    CONF_REMINDER_TIME,
    CONF_SHOW_PANEL,
    DEFAULT_REMINDER_DAYS,
    DEFAULT_REMINDER_REPEAT,
    DEFAULT_REMINDER_TIME,
    DOMAIN,
    NAME,
    READING_PERMISSION_ADMINS,
    READING_PERMISSIONS,
)
from .permissions import async_selectable_users
from .reminder import notify_targets


def _schema(
    defaults: dict[str, Any], hass: HomeAssistant | None = None, users: list[dict[str, str]] | None = None
) -> vol.Schema:
    fields: dict[Any, Any] = {
        vol.Required(CONF_SHOW_PANEL, default=defaults.get(CONF_SHOW_PANEL, True)): bool,
        vol.Required(CONF_PANEL_TITLE, default=defaults.get(CONF_PANEL_TITLE, NAME)): str,
        vol.Optional(
            CONF_AI_TASK_ENTITY,
            description={"suggested_value": defaults.get(CONF_AI_TASK_ENTITY)},
        ): selector.EntitySelector(selector.EntitySelectorConfig(domain="ai_task")),
        # reading reminder
        vol.Required(
            CONF_REMINDER_ENABLED, default=defaults.get(CONF_REMINDER_ENABLED, True)
        ): selector.BooleanSelector(),
        vol.Required(
            CONF_REMINDER_DAYS, default=defaults.get(CONF_REMINDER_DAYS, DEFAULT_REMINDER_DAYS)
        ): selector.NumberSelector(
            selector.NumberSelectorConfig(min=1, max=365, step=1, mode=selector.NumberSelectorMode.BOX)
        ),
        vol.Required(
            CONF_REMINDER_REPEAT, default=defaults.get(CONF_REMINDER_REPEAT, DEFAULT_REMINDER_REPEAT)
        ): selector.NumberSelector(
            selector.NumberSelectorConfig(min=1, max=60, step=1, mode=selector.NumberSelectorMode.BOX)
        ),
        vol.Required(
            CONF_REMINDER_TIME, default=defaults.get(CONF_REMINDER_TIME, DEFAULT_REMINDER_TIME)
        ): selector.TimeSelector(),
    }
    targets = notify_targets(hass) if hass is not None else []
    current = defaults.get(CONF_NOTIFY_TARGET)
    if current and current not in {t["value"] for t in targets}:
        targets.append({"value": current, "label": current})  # keep a target that is gone for now
    if targets:
        fields[vol.Optional(CONF_NOTIFY_TARGET, description={"suggested_value": current})] = (
            selector.SelectSelector(
                selector.SelectSelectorConfig(options=targets, mode=selector.SelectSelectorMode.DROPDOWN)
            )
        )
    # who may record readings (admins always may)
    fields[
        vol.Required(
            CONF_READING_PERMISSION,
            default=defaults.get(CONF_READING_PERMISSION, READING_PERMISSION_ADMINS),
        )
    ] = selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=READING_PERMISSIONS,
            mode=selector.SelectSelectorMode.LIST,
            translation_key=CONF_READING_PERMISSION,
        )
    )
    user_options = list(users or [])
    selected = list(defaults.get(CONF_READING_USERS) or [])
    known = {u["value"] for u in user_options}
    user_options += [{"value": user_id, "label": user_id} for user_id in selected if user_id not in known]
    if user_options:
        fields[vol.Optional(CONF_READING_USERS, default=selected)] = selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=user_options, multiple=True, mode=selector.SelectSelectorMode.DROPDOWN
            )
        )
    return vol.Schema(fields)


def _clean(user_input: dict[str, Any]) -> dict[str, Any]:
    """Store the numbers as int."""
    data = dict(user_input)
    for key in (CONF_REMINDER_DAYS, CONF_REMINDER_REPEAT):
        if key in data:
            data[key] = int(data[key])
    return data


class EnergyTrackerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the config flow."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Handle the initial step."""
        if user_input is not None:
            return self.async_create_entry(title=NAME, data={}, options=_clean(user_input))
        users = await async_selectable_users(self.hass)
        return self.async_show_form(step_id="user", data_schema=_schema({}, self.hass, users))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return EnergyTrackerOptionsFlow()


class EnergyTrackerOptionsFlow(OptionsFlow):
    """Handle options."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(data=_clean(user_input))
        users = await async_selectable_users(self.hass)
        return self.async_show_form(
            step_id="init", data_schema=_schema(dict(self.config_entry.options), self.hass, users)
        )
