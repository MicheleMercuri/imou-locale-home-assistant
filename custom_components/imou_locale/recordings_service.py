"""Authorize recording metadata against the camera's main stream entity."""
from datetime import date, datetime, time, timedelta

try:
    import probatio as schema
except ImportError:
    import voluptuous as schema

from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.util import dt as dt_util

from .api import CameraError, InvalidAuth
from .const import DOMAIN
from .recordings import STAMP, list_clips


def _camera_entity_id(hass, entry):
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("camera", DOMAIN, f"{entry.entry_id}_main_stream")
    entity = registry.async_get(entity_id) if entity_id else None
    if entity and entity.config_entry_id == entry.entry_id and entity.disabled_by is None:
        return entity_id
    return None


async def async_all_can_read(hass, entry):
    """MediaSourceItem has no user context. Include guests in every permission check."""
    users = [u for u in await hass.auth.async_get_users() if u.is_active and not u.system_generated]
    entity_id = _camera_entity_id(hass, entry)
    return bool(entity_id and users) and all(u.permissions.check_entity(entity_id, POLICY_READ) for u in users)


async def _require_reader(hass, entry, context):
    user = await hass.auth.async_get_user(context.user_id) if context.user_id else None
    entity_id = _camera_entity_id(hass, entry)
    if not user or not user.is_active or not entity_id or not user.permissions.check_entity(entity_id, POLICY_READ):
        raise Unauthorized(context=context)


async def _handle_recordings(hass, call):
    entry = hass.config_entries.async_get_entry(call.data["config_entry_id"])
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="recordings_camera_unavailable")
    await _require_reader(hass, entry, call.context)

    day, hour = call.data["date"], call.data["hour"]
    now = dt_util.now().replace(tzinfo=None)
    if type(day) is not date or day.year < 1970 or type(hour) is not int or not 0 <= hour <= 23:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="recordings_invalid_hour")
    start = datetime.combine(day, time(hour))
    if start > now:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="recordings_invalid_hour")
    try:
        index = await list_clips(entry.runtime_data.client, start, min(now, start + timedelta(seconds=3599)))
    except InvalidAuth:
        entry.async_start_reauth(hass)
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="invalid_auth") from None
    except CameraError:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="recordings_query_failed") from None
    await _require_reader(hass, entry, call.context)
    return {
        "recordings": [
            {"start": a.strftime(STAMP), "end": b.strftime(STAMP), "duration_seconds": int((b - a).total_seconds())}
            for a, b in index.clips
        ],
        "complete": index.complete,
    }


@callback
def async_register_recordings_service(hass):
    async def handle(call):
        return await _handle_recordings(hass, call)

    if not hass.services.has_service(DOMAIN, "list_recordings"):
        hass.services.async_register(
            DOMAIN, "list_recordings", handle,
            schema=schema.Schema({schema.Required("config_entry_id"): str, schema.Required("date"): cv.date,
                                  schema.Required("hour"): schema.All(int, schema.Range(min=0, max=23))}),
            supports_response=SupportsResponse.ONLY,
        )
