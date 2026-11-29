"""Read the native pan/tilt encoders through the same session as the movement buttons."""
try:
    import probatio as schema
except ImportError:
    import voluptuous as schema

from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers import entity_registry as er

from .api import CameraError
from .const import DOMAIN
from .events import _ptz_values


@callback
def async_register_position_service(hass):
    async def get_position(call):
        entry = hass.config_entries.async_get_entry(call.data["config_entry_id"])
        if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
            raise ServiceValidationError("Telecamera non disponibile")
        if user_id := call.context.user_id:
            user = await hass.auth.async_get_user(user_id)
            camera = er.async_get(hass).async_get_entity_id("camera", DOMAIN, f"{entry.entry_id}_main_stream")
            if not user or not camera or not user.permissions.check_entity(camera, POLICY_READ):
                raise Unauthorized(context=call.context)
        try:
            async with entry.runtime_data.client.transaction() as rpc:
                handle = (await rpc("ptz.factory.instance", {"channel": 0})).get("result")
                if type(handle) is not int or handle <= 0:
                    raise CameraError("PTZ non disponibile")
                reply = await rpc("ptz.getStatus", object_id=handle)
            state = _ptz_values(reply.get("params"))
            if "ptz_pan" not in state or "ptz_tilt" not in state:
                raise CameraError("Posizione non disponibile")
        except CameraError:
            raise HomeAssistantError("Posizione PTZ non disponibile") from None
        return {"pan_native": state["ptz_pan"], "tilt_native": state["ptz_tilt"],
                "moving": state.get("ptz_moving")}

    if not hass.services.has_service(DOMAIN, "get_position"):
        hass.services.async_register(DOMAIN, "get_position", get_position,
            schema=schema.Schema({schema.Required("config_entry_id"): str}),
            supports_response=SupportsResponse.ONLY)
