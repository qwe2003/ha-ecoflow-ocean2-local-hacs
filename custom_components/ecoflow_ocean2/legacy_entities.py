"""Preserve registered legacy entities whose local measurements are unverified."""

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo

from .const import CONF_MIGRATED_ENERGY_FLOOR, DOMAIN


def missing_keys(entries, serial, existing, platform):
    """Select only this entry's existing, unsupported IDs for one entity domain."""
    result = []
    for entry in entries:
        if entry.platform != DOMAIN or entry.entity_id.partition(".")[0] != platform:
            continue
        prefix = serial + "_"
        if not entry.unique_id.startswith(prefix):
            raise ValueError("Unexpected legacy entity identity")
        if entry.unique_id[len(prefix):] not in existing:
            result.append(entry)
    return result


class _UnavailableLegacy:
    _attr_available = False
    _attr_should_poll = False
    _attr_has_entity_name = False

    def __init__(self, registered, device):
        self._attr_unique_id = registered.unique_id
        self._attr_name = registered.original_name or registered.entity_id
        self._attr_icon = registered.original_icon
        self._attr_device_info = DeviceInfo(identifiers=set(device.identifiers))


class LegacyUnavailableSensor(_UnavailableLegacy, SensorEntity):
    """Retain a sensor until a verified local source exists."""

    def __init__(self, registered, device):
        super().__init__(registered, device)
        self._attr_native_unit_of_measurement = registered.unit_of_measurement
        self._attr_device_class = registered.original_device_class


class LegacyUnavailableBinarySensor(_UnavailableLegacy, BinarySensorEntity):
    """Retain a binary sensor without inventing a local state."""

    def __init__(self, registered, device):
        super().__init__(registered, device)
        self._attr_device_class = registered.original_device_class


def legacy_entities(hass, config_entry, existing, platform):
    """Recreate only legacy bindings for an explicitly migrated entry."""
    if CONF_MIGRATED_ENERGY_FLOOR not in config_entry.data:
        return []
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    entries = er.async_entries_for_config_entry(registry, config_entry.entry_id)
    cls = {"sensor": LegacyUnavailableSensor, "binary_sensor": LegacyUnavailableBinarySensor}[platform]
    result = []
    for registered in missing_keys(entries, config_entry.data["serial_number"], existing, platform):
        device = devices.async_get(registered.device_id) if registered.device_id else None
        if device is None or not device.identifiers:
            raise ValueError("A legacy entity has no registered device")
        result.append(cls(registered, device))
    return result
