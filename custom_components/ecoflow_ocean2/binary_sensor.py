"""Expose battery charging and grid exporting from local OCEAN 2 power."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import BATTERY_POWER, CONF_MIGRATED_ENERGY_FLOOR, CONF_SERIAL_NUMBER, DOMAIN, GRID
from .coordinator import Ocean2Coordinator

_BATTERY_CHARGING = BinarySensorEntityDescription(
    key="battery_charging",
    translation_key="battery_charging",
    device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
)
_GRID_EXPORTING = BinarySensorEntityDescription(
    key="grid_exporting", translation_key="grid_exporting"
)


async def async_setup_entry(
    _hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Add the existing binary sensor roles using local measurements."""
    serial = entry.data[CONF_SERIAL_NUMBER]
    entities = list(
        Ocean2BinarySensor(entry.runtime_data, serial, description)
        for description in (_BATTERY_CHARGING, _GRID_EXPORTING)
    )
    if CONF_MIGRATED_ENERGY_FLOOR in entry.data:
        from .legacy_entities import legacy_entities
        entities.extend(legacy_entities(
            _hass, entry, {_BATTERY_CHARGING.key, _GRID_EXPORTING.key}, "binary_sensor"
        ))
    async_add_entities(entities)


class Ocean2BinarySensor(CoordinatorEntity[Ocean2Coordinator], BinarySensorEntity):
    """Determine one operating state from a live power sample."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: Ocean2Coordinator,
        serial: str,
        description: BinarySensorEntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{serial}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)},
            name=f"EcoFlow OCEAN 2 Local ({serial[-4:]})",
        )

    @property
    def available(self) -> bool:
        """Require a fresh sample containing the source measurement."""
        return self.is_on is not None

    @property
    def is_on(self) -> bool | None:
        """Apply the historical charging or feed-in threshold."""
        is_charging = self.entity_description.key == _BATTERY_CHARGING.key
        source_key = BATTERY_POWER if is_charging else GRID
        value = self.coordinator.current_value(source_key)
        if value is None:
            return None
        return value > 20 if is_charging else value <= -30
