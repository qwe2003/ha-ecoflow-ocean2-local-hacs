"""Verify inverter and module device links on current and older HA APIs."""

import importlib
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from typing import Generic, TypeVar
import unittest
from unittest.mock import Mock, patch


_T = TypeVar("_T")
_SERIAL = "TEST123456789012"


class _CoordinatorEntity(Generic[_T]):
    def __init__(self, coordinator):
        self.coordinator = coordinator


class _CurrentDeviceInfo(SimpleNamespace):
    via_device_id: str


class _LegacyDeviceInfo(SimpleNamespace):
    via_device: tuple


class SensorDevicesTest(unittest.IsolatedAsyncioTestCase):
    async def setup_sensors(self, device_info):
        package = ModuleType("_ocean2_sensor_test")
        package.__path__ = [
            str(Path(__file__).resolve().parents[1] / "custom_components" / "ecoflow_ocean2")
        ]
        registry = Mock()
        registry.async_get_or_create.return_value = SimpleNamespace(id="inverter-device-id")
        get_registry = Mock(return_value=registry)
        modules = {
            package.__name__: package,
            f"{package.__name__}.coordinator": SimpleNamespace(Ocean2Coordinator=object),
            "homeassistant.components.sensor": SimpleNamespace(
                SensorDeviceClass=Mock(), SensorStateClass=Mock(),
                SensorEntity=type("SensorEntity", (), {}),
                SensorEntityDescription=SimpleNamespace,
            ),
            "homeassistant.config_entries": SimpleNamespace(ConfigEntry=object),
            "homeassistant.const": SimpleNamespace(
                PERCENTAGE="%", UnitOfEnergy=Mock(), UnitOfFrequency=Mock(), UnitOfPower=Mock()
            ),
            "homeassistant.core": SimpleNamespace(HomeAssistant=object),
            "homeassistant.helpers": SimpleNamespace(
                device_registry=SimpleNamespace(async_get=get_registry)
            ),
            "homeassistant.helpers.device_registry": SimpleNamespace(DeviceInfo=device_info),
            "homeassistant.helpers.entity_platform": SimpleNamespace(AddEntitiesCallback=object),
            "homeassistant.helpers.update_coordinator": SimpleNamespace(
                CoordinatorEntity=_CoordinatorEntity
            ),
        }
        with patch.dict(sys.modules, modules):
            sensor = importlib.import_module(f"{package.__name__}.sensor")
        entry = SimpleNamespace(
            data={"serial_number": _SERIAL},
            entry_id="test-entry",
            runtime_data=SimpleNamespace(battery_capacity_kwh=10),
        )
        entities = {}

        def add_entities(new_entities):
            if device_info is _CurrentDeviceInfo:
                # The inverter must exist before HA receives any module entity.
                registry.async_get_or_create.assert_called_once_with(
                    config_entry_id="test-entry", identifiers={("ecoflow_ocean2", _SERIAL)},
                    name="EcoFlow OCEAN 2 Local (9012)", manufacturer="EcoFlow", model="OCEAN 2",
                )
            entities.update((entity.entity_description.key, entity) for entity in new_entities)

        await sensor.async_setup_entry(object(), entry, add_entities)
        return entities, get_registry

    async def test_links_both_modules_to_registered_inverter_id(self):
        entities, _ = await self.setup_sensors(_CurrentDeviceInfo)
        for number in (1, 2):
            with self.subTest(module=number):
                module = entities[f"module_{number}_soc"]
                self.assertEqual(module._attr_unique_id, f"{_SERIAL}_module_{number}_soc")
                info = module._attr_device_info
                self.assertEqual(info.identifiers, {("ecoflow_ocean2", f"{_SERIAL}_module{number}")})
                self.assertEqual(info.via_device_id, "inverter-device-id")
                self.assertFalse(hasattr(info, "via_device"))
        for key in ("battery_soc", "estimated_remaining_battery_energy"):
            info = entities[key]._attr_device_info
            self.assertEqual(info.identifiers, {("ecoflow_ocean2", _SERIAL)})
            self.assertFalse(hasattr(info, "via_device_id"))

    async def test_legacy_api_retains_identifier_based_link(self):
        entities, get_registry = await self.setup_sensors(_LegacyDeviceInfo)
        get_registry.assert_not_called()
        info = entities["module_1_soc"]._attr_device_info
        self.assertEqual(info.via_device, ("ecoflow_ocean2", _SERIAL))
        self.assertFalse(hasattr(info, "via_device_id"))
