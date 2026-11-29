"""Home Assistant actions for one movement detection area on a selected camera."""

import asyncio

try:
    import probatio as schema
except ImportError:
    import voluptuous as schema

from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers import entity_registry as er

from .api import CameraError, InvalidAuth
from .const import DOMAIN
from .features import read_motion_region, updated_motion_region


async def _get_table(rpc):
    response = await rpc("configManager.getConfig", {"name": "MotionDetect"})
    params = response.get("params")
    return params.get("table") if isinstance(params, dict) else None


async def _handle_region(hass: HomeAssistant, call: ServiceCall):
    entry = hass.config_entries.async_get_entry(call.data["config_entry_id"])
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="region_camera_unavailable")

    writing = call.service == "set_motion_region"
    if user_id := call.context.user_id:
        user = await hass.auth.async_get_user(user_id)
        entity_id = er.async_get(hass).async_get_entity_id(
            "switch", DOMAIN, f"{entry.entry_id}_motion_detection"
        )
        policy = POLICY_CONTROL if writing else POLICY_READ
        if user is None or not entity_id or not user.permissions.check_entity(entity_id, policy):
            raise Unauthorized(context=call.context)

    region = call.data["region"]
    try:
        async with entry.runtime_data.client.transaction() as rpc:
            table = await _get_table(rpc)
            current = read_motion_region(table, region)
            if writing:
                requested = call.data["rows"]
                updated = updated_motion_region(table, region, requested)
                if requested != current:
                    await rpc("configManager.setConfig", {
                        "name": "MotionDetect", "table": updated, "options": [],
                    })
                    for delay in (0, 0.4, 1.0):
                        if delay:
                            await asyncio.sleep(delay)
                        current = read_motion_region(await _get_table(rpc), region)
                        if current == requested:
                            break
                    else:
                        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="region_unconfirmed")
    except ValueError:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_region") from None
    except InvalidAuth:
        entry.async_start_reauth(hass)
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="invalid_auth") from None
    except CameraError:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="region_request_failed") from None

    if call.return_response:
        return {"region": region, "rows": current}
    return None


@callback
def async_register_region_services(hass: HomeAssistant) -> None:
    async def handle(call: ServiceCall):
        return await _handle_region(hass, call)

    fields = {
        schema.Required("config_entry_id"): str,
        schema.Required("region"): schema.All(int, schema.Range(min=1, max=4)),
    }
    row_schema = schema.All(str, schema.Match(r"^[01]{22}\Z"))
    for name, extra, support in (
        ("get_motion_region", {}, SupportsResponse.ONLY),
        ("set_motion_region", {schema.Required("rows"): schema.All([row_schema], schema.Length(min=18, max=18))},
         SupportsResponse.OPTIONAL),
    ):
        if not hass.services.has_service(DOMAIN, name):
            hass.services.async_register(
                DOMAIN, name, handle, schema=schema.Schema({**fields, **extra}),
                supports_response=support,
            )
