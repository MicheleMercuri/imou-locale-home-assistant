"""Named modes supported by the camera firmware."""
from homeassistant.components.select import SelectEntity
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN
from .entity import ConfigEntity, setup_config_entities
from .ptz import dashboard_preset_slots, get_ptz

PARALLEL_UPDATES = 1
NO_PRESET = "none"


async def async_setup_entry(hass, entry, async_add_entities):
    setup_config_entities(entry, "select", FeatureSelect, async_add_entities)
    ptz = get_ptz(entry)

    def add_preset_selector(caps):
        if slots := dashboard_preset_slots(caps):
            async_add_entities([PresetSlotSelect(entry, ptz, slots)])

    entry.async_on_unload(ptz.when_capabilities_known(add_preset_selector))


class PresetSlotSelect(SelectEntity, RestoreEntity):
    """Choose the target of the recall button locally in Home Assistant."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "ptz_preset_slot"
    _attr_icon = "mdi:format-list-numbered"

    def __init__(self, entry, ptz, slots):
        self._ptz = ptz
        self._attr_options = [NO_PRESET, *(str(slot) for slot in slots)]
        self._attr_unique_id = f"{entry.entry_id}_ptz_preset_slot"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)})

    @property
    def current_option(self):
        if self._ptz.selected_preset is None:
            return NO_PRESET
        return str(self._ptz.selected_preset)

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        previous = await self.async_get_last_state()
        option = previous.state if previous else NO_PRESET
        self._ptz.selected_preset = int(option) if option in self.options and option != NO_PRESET else None

    async def async_select_option(self, option):
        if option not in self.options:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="preset_slot_invalid")
        self._ptz.selected_preset = None if option == NO_PRESET else int(option)
        self.async_write_ha_state()


class FeatureSelect(ConfigEntity, SelectEntity):
    def __init__(self, entry, feature):
        super().__init__(entry, feature)
        self._attr_options = list(feature.options)

    @property
    def current_option(self):
        return self.value

    async def async_select_option(self, option):
        await self._write(option)
