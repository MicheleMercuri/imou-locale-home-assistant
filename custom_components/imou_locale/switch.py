"""On/off device settings."""
from homeassistant.components.switch import SwitchEntity
from .entity import ConfigEntity, setup_config_entities

PARALLEL_UPDATES = 1


async def async_setup_entry(hass, entry, async_add_entities):
    setup_config_entities(entry, "switch", FeatureSwitch, async_add_entities)


class FeatureSwitch(ConfigEntity, SwitchEntity):
    @property
    def available(self):
        if self.feature.key == "motion_detection":
            # HA skips service calls to unavailable entities. Keep the configured
            # switch addressable so the caller can receive the actual I/O error.
            return self.coordinator.data is not None and type(self.value) is bool
        return super().available

    @property
    def assumed_state(self):
        if self.feature.key == "motion_detection":
            return self.coordinator.motion_assumed
        return super().assumed_state

    async def async_update(self):
        if self.feature.key == "motion_detection":
            await self.coordinator.async_refresh_motion()
        else:
            await super().async_update()

    @property
    def is_on(self):
        return self.value

    async def async_turn_on(self, **kwargs):
        await self._write(True)

    async def async_turn_off(self, **kwargs):
        await self._write(False)
