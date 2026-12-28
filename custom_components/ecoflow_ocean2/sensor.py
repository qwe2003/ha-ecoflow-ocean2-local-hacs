"""Expose OCEAN 2 measurements using the existing registry keys."""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONF_SERIAL_NUMBER,
    DOMAIN,
    CONF_MIGRATED_ENERGY_FLOOR,
    ESTIMATED_REMAINING_ENERGY,
    GRID,
    HOUSE,
    SOC,
    SOLAR,
)
from .coordinator import Ocean2Coordinator

_DATA_KEYS = {
    "house_power": HOUSE,
    "grid_power": GRID,
    "pv_power": SOLAR,
    "battery_soc": SOC,
}
_MODULE_NUMBERS = {"module_1_soc": 1, "module_2_soc": 2}

_ESTIMATED_ENERGY_SENSOR = SensorEntityDescription(
    key=ESTIMATED_REMAINING_ENERGY,
    translation_key=ESTIMATED_REMAINING_ENERGY,
    device_class=SensorDeviceClass.ENERGY_STORAGE,
    state_class=SensorStateClass.MEASUREMENT,
    native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    suggested_display_precision=2,
)

_SENSORS = (
    *(
        SensorEntityDescription(
            key=key,
            translation_key=key,
            device_class=SensorDeviceClass.POWER,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfPower.WATT,
            suggested_display_precision=0,
        )
        for key in (
            "house_power",
            "grid_power",
            "pv_power",
            "battery_power",
            "pv_string_1_power",
            "pv_string_2_power",
            "pv_string_3_power",
        )
    ),
    SensorEntityDescription(
        key="grid_frequency",
        translation_key="grid_frequency",
        device_class=SensorDeviceClass.FREQUENCY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfFrequency.HERTZ,
    ),
    *(
        SensorEntityDescription(
            key=key,
            translation_key=key,
            device_class=SensorDeviceClass.BATTERY,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=PERCENTAGE,
        )
        for key in ("battery_soc", *_MODULE_NUMBERS)
    ),
    *(
        SensorEntityDescription(
            key=key,
            translation_key=key,
            device_class=SensorDeviceClass.ENERGY,
            state_class=SensorStateClass.TOTAL_INCREASING,
            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        )
        for key in (
            "pv_produced_energy",
            "grid_imported_energy",
            "grid_exported_energy",
            "battery_charged_energy",
            "battery_discharged_energy",
            "house_consumed_energy",
        )
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Add the measurements tracked by the local coordinator."""
    serial = entry.data[CONF_SERIAL_NUMBER]
    coordinator = entry.runtime_data
    descriptions = _SENSORS
    if coordinator.battery_capacity_kwh is not None:
        descriptions = (*descriptions, _ESTIMATED_ENERGY_SENSOR)

    inverter = {
        "identifiers": {(DOMAIN, serial)},
        "name": f"EcoFlow OCEAN 2 Local ({serial[-4:]})",
        "manufacturer": "EcoFlow",
        "model": "OCEAN 2",
    }
    inverter_info = DeviceInfo(**inverter)
    if "via_device_id" in DeviceInfo.__annotations__:
        # Register the inverter before submitting module entities so that its ID exists
        # on a fresh install and for any order in which HA adds the entities.
        registry = dr.async_get(hass)
        inverter_device = registry.async_get_or_create(
            config_entry_id=entry.entry_id, **inverter
        )
        link = {"via_device_id": inverter_device.id}
    else:
        link = {"via_device": (DOMAIN, serial)}

    module_info = {
        key: DeviceInfo(
            identifiers={(DOMAIN, f"{serial}_module{number}")},
            name=f"Battery Module {number}",
            **link,
        )
        for key, number in _MODULE_NUMBERS.items()
    }
    entities = list(
        Ocean2Sensor(
            coordinator, serial, description, module_info.get(description.key, inverter_info)
        )
        for description in descriptions
    )
    if CONF_MIGRATED_ENERGY_FLOOR in entry.data:
        from .legacy_entities import legacy_entities
        entities.extend(legacy_entities(hass, entry, {d.key for d in descriptions}, "sensor"))
    async_add_entities(entities)


class Ocean2Sensor(CoordinatorEntity[Ocean2Coordinator], SensorEntity):
    """A read-only measurement from an OCEAN 2 device."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: Ocean2Coordinator,
        serial: str,
        description: SensorEntityDescription,
        device_info: DeviceInfo,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{serial}_{description.key}"
        self._data_key = _DATA_KEYS.get(description.key, description.key)
        self._attr_device_info = device_info

    @property
    def available(self) -> bool:
        """Require a fresh sample containing this measurement."""
        return self.native_value is not None

    @property
    def native_value(self) -> int | float | None:
        """Report the current measurement with the established grid deadband."""
        value = self.coordinator.current_value(self._data_key)
        if value is not None and self._data_key == GRID and abs(value) < 30:
            return 0
        return value
