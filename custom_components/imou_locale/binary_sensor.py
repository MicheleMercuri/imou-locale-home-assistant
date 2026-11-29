"""Detection events and binary camera diagnostics."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory

from .entity import ConfigEntity, setup_config_entities
from .events import DiagnosticValue, setup_diagnostics

PARALLEL_UPDATES = 0
DEVICE_CLASSES = {
    "event_stream_online": BinarySensorDeviceClass.CONNECTIVITY,
    "motion_active": BinarySensorDeviceClass.MOTION,
    "vehicle_active": BinarySensorDeviceClass.MOTION,
    "human_active": BinarySensorDeviceClass.OCCUPANCY,
    "audio_active": BinarySensorDeviceClass.SOUND,
    "video_blind_active": BinarySensorDeviceClass.TAMPER,
    "pet_active": BinarySensorDeviceClass.MOTION,
    "storage_error": BinarySensorDeviceClass.PROBLEM,
    "ptz_moving": BinarySensorDeviceClass.MOVING,
}


async def async_setup_entry(hass, entry, async_add_entities):
    setup_config_entities(entry, "binary_sensor", FeatureBinarySensor, async_add_entities)
    setup_diagnostics(entry, CameraBinarySensor, set(DEVICE_CLASSES), async_add_entities)


class FeatureBinarySensor(ConfigEntity, BinarySensorEntity):
    @property
    def is_on(self):
        return self.value


class CameraBinarySensor(DiagnosticValue, BinarySensorEntity):
    def __init__(self, entry, key):
        super().__init__(entry, key)
        self._attr_device_class = DEVICE_CLASSES[key]
        if key in ("event_stream_online", "storage_error", "ptz_moving"):
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def is_on(self):
        return self.value
