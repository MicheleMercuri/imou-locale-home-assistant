"""Configure direct LAN access to the camera from Home Assistant."""

from collections.abc import Mapping
from contextlib import suppress
from typing import Any

try:
    import probatio as schema
except ImportError:  # Home Assistant versions using voluptuous for config flows
    import voluptuous as schema

from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .api import CameraError, InvalidAuth, MotionClient, MotionUnavailable, normalize_host
from .const import DEFAULT_PORT, DOMAIN

PASSWORD_FIELD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


class ImouConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def _validate(self, data: dict[str, Any]) -> dict[str, str]:
        try:
            data[CONF_HOST] = normalize_host(data[CONF_HOST])
        except ValueError:
            return {CONF_HOST: "invalid_host"}
        if not data[CONF_USERNAME] or not data[CONF_PASSWORD]:
            return {"base": "invalid_auth"}
        client = MotionClient(
            data[CONF_HOST], data[CONF_PORT], data[CONF_USERNAME], data[CONF_PASSWORD]
        )
        try:
            await client.read()
        except InvalidAuth:
            return {"base": "invalid_auth"}
        except MotionUnavailable:
            return {"base": "motion_unavailable"}
        except CameraError:
            return {"base": "cannot_connect"}
        finally:
            with suppress(CameraError):
                await client.close()
        return {}

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            data = dict(user_input)
            errors = await self._validate(data)
            if not errors:
                self._async_abort_entries_match({key: data[key] for key in (CONF_HOST, CONF_PORT)})
                return self.async_create_entry(title="Imou Locale", data=data)
        previous = user_input or {}
        return self.async_show_form(
            step_id="user",
            data_schema=schema.Schema(
                {
                    schema.Required(CONF_HOST, default=previous.get(CONF_HOST, "")): str,
                    schema.Required(CONF_PORT, default=previous.get(CONF_PORT, DEFAULT_PORT)): cv.port,
                    schema.Required(CONF_USERNAME): str,
                    schema.Required(CONF_PASSWORD): PASSWORD_FIELD,
                }
            ),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]):
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        errors = {}
        if user_input is not None:
            entry = self._get_reauth_entry()
            data = {**entry.data, **user_input}
            errors = await self._validate(data)
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={key: data[key] for key in (CONF_USERNAME, CONF_PASSWORD)}
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=schema.Schema({
                schema.Required(CONF_USERNAME): str,
                schema.Required(CONF_PASSWORD): PASSWORD_FIELD,
            }),
            errors=errors,
        )
