"""Directional controls for the axes reported by the camera."""

from homeassistant.components.button import ButtonEntity
from homeassistant.exceptions import HomeAssistantError, PlatformNotReady
from homeassistant.helpers.device_registry import DeviceInfo

from .api import CameraError
from .const import DOMAIN
from .ptz import DIRECTIONS, dashboard_preset_slots, get_ptz
from .siren_action import async_siren_buttons

# The controller serializes movements. A stop must be able to interrupt a pulse.
PARALLEL_UPDATES = 0


async def async_setup_entry(hass, entry, async_add_entities):
    ptz = get_ptz(entry)
    try:
        caps = await ptz.capabilities()
    except CameraError:
        raise PlatformNotReady("I controlli PTZ non rispondono") from None
    buttons = [
        PtzButton(entry, ptz, key, icon)
        for key, (_, axis, icon) in DIRECTIONS.items()
        if caps.get(axis) is True
    ]
    if buttons:
        buttons.append(PtzButton(entry, ptz, "ptz_stop", "mdi:stop"))
    if dashboard_preset_slots(caps):
        buttons.append(PtzButton(entry, ptz, "ptz_recall_selected_preset", "mdi:crosshairs-gps"))
    try:
        buttons.extend(await async_siren_buttons(entry))
    except CameraError:
        raise PlatformNotReady("Le capacità dell’altoparlante non sono ancora disponibili") from None
    async_add_entities(buttons)


class PtzButton(ButtonEntity):
    _attr_has_entity_name = True

    def __init__(self, entry, ptz, key, icon):
        self._ptz = ptz
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)})
        self._attr_icon = icon

    async def async_press(self):
        try:
            if self._attr_translation_key == "ptz_stop":
                await self._ptz.stop()
            elif self._attr_translation_key == "ptz_recall_selected_preset":
                number = self._ptz.selected_preset
                if number is None:
                    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="preset_slot_required")
                await self._ptz.preset(number)
            else:
                await self._ptz.nudge(self._attr_translation_key)
        except CameraError:
            raise HomeAssistantError("La telecamera non ha confermato il comando PTZ") from None
