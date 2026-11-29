"""Numeric device settings."""
from homeassistant.components.number import NumberEntity, NumberMode
from .entity import ConfigEntity, setup_config_entities

PARALLEL_UPDATES = 1


async def async_setup_entry(hass, entry, async_add_entities):
    setup_config_entities(entry, "number", FeatureNumber, async_add_entities)


class FeatureNumber(ConfigEntity, NumberEntity):
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(self, entry, feature):
        super().__init__(entry, feature)
        self._attr_native_min_value = feature.minimum
        self._attr_native_max_value = feature.maximum

    @property
    def native_value(self):
        return self.value

    async def async_set_native_value(self, value):
        if not float(value).is_integer():
            raise ValueError("È richiesto un intero")
        await self._write(int(value))
