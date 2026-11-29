"""Camera storage, native PTZ coordinates and last detection times."""

from datetime import datetime

from homeassistant.components.sensor import RestoreSensor, SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory, PERCENTAGE, UnitOfInformation

from .entity import ConfigEntity, setup_config_entities
from .events import DiagnosticValue, setup_diagnostics

PARALLEL_UPDATES = 0
SENSOR_KEYS = {"storage_total", "storage_used", "storage_free", "storage_used_percent", "ptz_pan", "ptz_tilt"}
LAST_DETECTIONS = {
    "motion_active": "last_motion_detected",
    "human_active": "last_human_detected",
    "vehicle_active": "last_vehicle_detected",
}


async def async_setup_entry(hass, entry, async_add_entities):
    setup_config_entities(entry, "sensor", FeatureSensor, async_add_entities)
    setup_diagnostics(entry, CameraSensor, SENSOR_KEYS, async_add_entities)
    setup_diagnostics(entry, LastDetectionSensor, set(LAST_DETECTIONS), async_add_entities)


class FeatureSensor(ConfigEntity, SensorEntity):
    @property
    def native_value(self):
        return self.value


class LastDetectionSensor(DiagnosticValue, RestoreSensor):
    """Time HA last received a confirmed Start or Pulse on this channel."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, entry, detector):
        super().__init__(entry, LAST_DETECTIONS[detector])
        self._detection_updates = detector

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        previous = await self.async_get_last_sensor_data()
        if previous is not None:
            value = previous.native_value
            if isinstance(value, datetime) and value.utcoffset() is not None:
                self._events.last_detections.setdefault(self._detection_updates, value)

    @property
    def available(self):
        return True

    @property
    def native_value(self):
        return self._events.last_detections.get(self._detection_updates)


class CameraSensor(DiagnosticValue, SensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry, key):
        super().__init__(entry, key)
        if key in ("storage_total", "storage_used", "storage_free"):
            self._attr_device_class = SensorDeviceClass.DATA_SIZE
            self._attr_native_unit_of_measurement = UnitOfInformation.BYTES
            self._attr_suggested_unit_of_measurement = UnitOfInformation.GIGABYTES
        elif key == "storage_used_percent":
            self._attr_native_unit_of_measurement = PERCENTAGE
        if key.startswith("storage_"):
            self._attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def extra_state_attributes(self):
        if self.key == "storage_free" and "storage_free_estimated" in self._events.values:
            return {"estimated": self._events.values["storage_free_estimated"]}
        return None

    @property
    def native_value(self):
        return self.value
