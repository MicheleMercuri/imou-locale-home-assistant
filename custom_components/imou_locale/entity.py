"""Entities discovered from readable device settings."""
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .features import FEATURES


def config_entities(entry, kind, cls):
    return [cls(entry, feature) for feature in FEATURES.values()
            if feature.kind == kind and feature.key in entry.runtime_data.data]


def setup_config_entities(entry, kind, cls, async_add_entities):
    """Register a feature once, including one that first appears after setup."""
    known = set()

    def discover():
        new = []
        for feature in FEATURES.values():
            if feature.kind == kind and feature.key not in known and feature.key in entry.runtime_data.data:
                known.add(feature.key)
                new.append(cls(entry, feature))
        if new:
            async_add_entities(new)

    discover()
    entry.async_on_unload(entry.runtime_data.async_add_listener(discover))


class ConfigEntity(CoordinatorEntity):
    _attr_has_entity_name = True

    def __init__(self, entry, feature):
        super().__init__(entry.runtime_data)
        self.feature = feature
        self._attr_unique_id = f"{entry.entry_id}_{feature.key}"
        self._attr_translation_key = feature.key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)}, name=entry.title, manufacturer="Imou",
        )

    @property
    def available(self):
        return super().available and self.feature.key in self.coordinator.data

    @property
    def value(self):
        return self.coordinator.data.get(self.feature.key)

    async def _write(self, value):
        await self.coordinator.async_set_feature(self.feature.key, value)
