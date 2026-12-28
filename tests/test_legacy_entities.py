"""Preserve unsupported registry bindings without inventing measurements."""

import importlib
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch


class LegacyEntitiesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        package = ModuleType("_ocean2_legacy_test")
        package.__path__ = [
            str(Path(__file__).resolve().parents[1] / "custom_components" / "ecoflow_ocean2")
        ]
        cls.registry = SimpleNamespace(async_get=lambda key: cls.device)
        cls.device = SimpleNamespace(identifiers={("ecoflow_ocean2", "module")})
        cls.entries = []
        modules = {
            package.__name__: package,
            "homeassistant.components.binary_sensor": SimpleNamespace(
                BinarySensorEntity=type("BinarySensorEntity", (), {})
            ),
            "homeassistant.components.sensor": SimpleNamespace(
                SensorEntity=type("SensorEntity", (), {})
            ),
            "homeassistant.helpers": SimpleNamespace(
                device_registry=SimpleNamespace(async_get=lambda hass: cls.registry),
                entity_registry=SimpleNamespace(
                    async_get=lambda hass: object(),
                    async_entries_for_config_entry=lambda registry, entry: cls.entries,
                ),
            ),
            "homeassistant.helpers.device_registry": SimpleNamespace(DeviceInfo=lambda **kw: kw),
        }
        with patch.dict(sys.modules, modules):
            cls.legacy = importlib.import_module(package.__name__ + ".legacy_entities")

    def entry(self, key, platform="sensor", **overrides):
        data = dict(platform="ecoflow_ocean2", entity_id=platform + "." + key,
                    unique_id="TEST_" + key, device_id="device", original_name=key,
                    original_icon=None, original_device_class=None, unit_of_measurement="A")
        return SimpleNamespace(**(data | overrides))

    def test_selects_only_missing_matching_domain(self):
        entries = [self.entry("known"), self.entry("old"), self.entry("flag", "binary_sensor")]
        self.assertEqual(self.legacy.missing_keys(entries, "TEST", {"known"}, "sensor"), [entries[1]])
        with self.assertRaises(ValueError):
            self.legacy.missing_keys([self.entry("old", unique_id="OTHER_old")], "TEST", set(), "sensor")

    def test_migrated_entries_are_unavailable_and_keep_device_identity(self):
        self.__class__.entries = [self.entry("old"), self.entry("flag", "binary_sensor")]
        config = SimpleNamespace(data={"serial_number": "TEST", "migrated_energy_floor": {}}, entry_id="test")
        from_name = self.legacy.CONF_MIGRATED_ENERGY_FLOOR
        config.data[from_name] = {}
        for platform in ("sensor", "binary_sensor"):
            entity, = self.legacy.legacy_entities(object(), config, set(), platform)
            self.assertFalse(entity._attr_available)
            self.assertEqual(entity._attr_device_info["identifiers"], self.device.identifiers)
        config.data.pop(from_name)
        self.assertEqual(self.legacy.legacy_entities(object(), config, set(), "sensor"), [])
