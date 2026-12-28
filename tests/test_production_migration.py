"""Verify the cutover transaction against synthetic HA registries and Recorder."""

import asyncio
import importlib
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


_COMPONENT = Path(__file__).resolve().parents[1] / "custom_components/ecoflow_ocean2"


def load_component():
    package = ModuleType("_ocean2_production_test")
    package.__path__ = [str(_COMPONENT)]
    modules = {
        package.__name__: package,
        "homeassistant.components.recorder": SimpleNamespace(get_instance=Mock()),
        "homeassistant.components.recorder.db_schema": SimpleNamespace(
            States=object, StatesMeta=object, StatisticsMeta=object, StatisticsShortTerm=object,
        ),
        "homeassistant.components.recorder.util": SimpleNamespace(session_scope=Mock()),
        "homeassistant.helpers": SimpleNamespace(device_registry=Mock(), entity_registry=Mock()),
        "homeassistant.helpers.storage": SimpleNamespace(Store=Mock()),
        "sqlalchemy": SimpleNamespace(select=Mock()),
        "sqlalchemy.exc": SimpleNamespace(SQLAlchemyError=type("SQLAlchemyError", (Exception,), {})),
    }
    with patch.dict(sys.modules, modules):
        migration = importlib.import_module(f"{package.__name__}.production_migration")
        plan = importlib.import_module(f"{package.__name__}.production_plan")
        client = importlib.import_module(f"{package.__name__}.client")
        return migration, plan.COUNTERS, client.TimeoutPhase


migration, COUNTERS, TimeoutPhase = load_component()


class ProductionMigrationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.data = {"device_sn": "TEST123456789012", "token": "synthetic-secret"}
        self.entry = SimpleNamespace(
            entry_id="current-entry", domain="ecoflow_ocean2", unique_id=self.data["device_sn"],
            data=dict(self.data), disabled_by="user", version=1, state=SimpleNamespace(value="not_loaded"),
        )
        self.entries = SimpleNamespace(
            async_entries=Mock(return_value=[self.entry]),
            async_set_disabled_by=AsyncMock(side_effect=self.set_disabled_by),
            async_update_entry=Mock(side_effect=self.update_entry),
        )
        self.hass = SimpleNamespace(data={}, config_entries=self.entries)
        serial = self.entry.unique_id
        self.modes = {"fail_load": False, "fail_unload": False}
        self.devices = {
            f"device-{n}": SimpleNamespace(
                id=f"device-{n}", identifiers={("ecoflow_ocean2", f"{serial}_{n}")},
                via_device_id="device-0" if n else None, config_entry_id=self.entry.entry_id,
                config_subentry_id=None, disabled_by="config_entry",
            ) for n in range(3)
        }
        roles = sorted(COUNTERS) + [f"value_{index}" for index in range(49)]
        self.entities = {}
        self.initial = {}
        for index, role in enumerate(roles):
            entity_id = f"sensor.{role}"
            self.entities[entity_id] = SimpleNamespace(
                entity_id=entity_id, id=f"internal-{role}", unique_id=f"{serial}_{role}",
                device_id="device-0" if role in COUNTERS else f"device-{index % 3}",
                platform="ecoflow_ocean2", config_entry_id=self.entry.entry_id,
                config_subentry_id=None, disabled_by="config_entry",
            )
            if role in COUNTERS:
                self.initial[role] = {
                    "entity_id": entity_id, "initial_kwh": index + 10, "last_updated_ts": 1000,
                    "statistics_start_ts": 900, "statistics_state_kwh": index + 9,
                    "statistics_sum_kwh": index + 8,
                }
        self.entities["sensor.inverted_battery"] = SimpleNamespace(
            entity_id="sensor.inverted_battery", id="internal-inversion",
            unique_id="energy_power_battery_inverted_sensor_battery",
            device_id="device-0", platform="energy", config_entry_id=None,
            config_subentry_id=None, disabled_by="device",
        )
        digest = "a" * 64
        snapshots = {name: digest for name in (
            ".storage/core.config_entries", ".storage/core.entity_registry",
            ".storage/core.device_registry", "home-assistant_v2.db",
        )}
        body = {
            "format": 2, "status": "preview_only", "production_approved": False,
            "entities_checked": 56, "existing_entry_id": self.entry.entry_id,
            "snapshot_captured_at": "2023-01-01T00:00:00+00:00",
            "snapshot_sha256": snapshots,
            "review_baseline_sha256": {name: digest for name in ("entities", "devices", "inventory")},
            "cloud_entry_data_sha256": migration.fingerprint(self.entry.data),
            "registry_bindings_sha256": migration.fingerprint(migration.binding_snapshot(
                [vars(entity) for entity in self.entities.values()],
                [vars(device) for device in self.devices.values()],
            )),
            "registry_disable_states": {
                "entities": dict.fromkeys(self.entities),
                "devices": dict.fromkeys(self.devices),
            },
            "target": {"host": "192.168.1.12", "port": 502, "transport": "local_modbus"},
            "initial_energy_counters": self.initial,
            "rollback": {"archive_sha256": digest, "required_files_verified": [
                *snapshots, "configuration.yaml", "custom_components/ecoflow_ocean2/__init__.py",
                "custom_components/ecoflow_ocean2/manifest.json",
            ]},
        }
        self.digest = migration.fingerprint(body)
        self.plan = {**body, "review_sha256": self.digest}
        self.stored = None
        self.store = SimpleNamespace(
            async_load=AsyncMock(side_effect=lambda: self.stored),
            async_save=AsyncMock(side_effect=self.save),
            async_remove=AsyncMock(side_effect=self.remove),
        )
        self.probe = SimpleNamespace(read=AsyncMock(), close=AsyncMock())
        self.registry = SimpleNamespace(async_get=self.entities.get)
        self.dev_registry = SimpleNamespace(async_get=self.devices.get)
        self.observed = {
            role: (counter["initial_kwh"], counter["last_updated_ts"],
                   counter["statistics_state_kwh"], counter["statistics_sum_kwh"],
                   counter["statistics_start_ts"])
            for role, counter in self.initial.items()
        }
        self.recorder = SimpleNamespace(
            async_block_till_done=AsyncMock(),
            async_add_executor_job=AsyncMock(side_effect=lambda *_args: self.observed),
        )
        patches = patch.multiple(
            migration, Store=Mock(return_value=self.store), Client=Mock(return_value=self.probe),
            er=SimpleNamespace(async_get=Mock(return_value=self.registry),
                               async_entries_for_config_entry=Mock(side_effect=self.entry_entities)),
            dr=SimpleNamespace(async_get=Mock(return_value=self.dev_registry)),
            get_instance=Mock(return_value=self.recorder),
        )
        patches.start()
        self.addCleanup(patches.stop)

    def entry_entities(self, _registry, entry_id):
        return [entity for entity in self.entities.values() if entity.config_entry_id == entry_id]

    def update_entry(self, entry, *, data):
        entry.data = dict(data)

    async def set_disabled_by(self, _entry_id, disabled):
        if disabled is not None and self.modes["fail_unload"]:
            return False
        self.entry.disabled_by = disabled
        self.entry.state.value = "not_loaded" if disabled or self.modes["fail_load"] else "loaded"
        for entity in self.entities.values():
            entity.disabled_by = (
                "device" if entity.platform == "energy" else "config_entry"
            ) if disabled else None
        for device in self.devices.values():
            device.disabled_by = "config_entry" if disabled else None
        return not self.modes["fail_load"] or bool(disabled)

    def save(self, data):
        self.stored = dict(data)

    def remove(self):
        self.stored = None

    async def apply(self, confirmation=None):
        if confirmation is None:
            confirmation = f"MIGRATE {self.digest}"
        await migration.async_apply_production(
            self.hass, self.entry, self.plan, self.digest, confirmation=confirmation
        )

    async def test_preview_reads_only_and_wrong_confirmation_quits_before_ha(self):
        await migration.async_preview_production(self.hass, self.entry, self.plan, self.digest)
        migration.Client.assert_not_called()
        self.store.async_save.assert_not_awaited()
        with self.assertRaisesRegex(ValueError, "Explicit"):
            await self.apply(confirmation="wrong")
        migration.Client.assert_not_called()
        self.entries.async_update_entry.assert_not_called()

    async def test_confirmed_plan_migrates_existing_entry_and_seeds_all_six(self):
        await self.apply()
        migration.Client.assert_called_once_with("192.168.1.12", self.entry.unique_id, 502)
        self.probe.close.assert_awaited_once()
        self.assertEqual(self.entry.entry_id, "current-entry")
        self.assertEqual(self.entry.data["transport"], "local_modbus")
        self.assertNotIn("lab_auxiliary", self.entry.data)
        self.assertNotIn("token", self.entry.data)
        self.assertEqual(self.stored, {key: item["initial_kwh"] for key, item in self.initial.items()})
        self.assertIsNone(self.entry.disabled_by)
        self.assertEqual(self.entry.data["migrated_energy_floor"], self.stored)

    async def test_registry_drift_blocks_apply_before_socket_or_write(self):
        self.devices["device-1"].via_device_id = "device-2"
        with self.assertRaisesRegex(ValueError, "identifiers changed"):
            await self.apply()
        migration.Client.assert_not_called()
        self.store.async_save.assert_not_awaited()

    async def test_counter_drift_after_device_probe_blocks_before_write(self):
        def probe():
            role = next(iter(self.observed))
            self.observed[role] = (99, *self.observed[role][1:])

        self.probe.read.side_effect = probe
        with self.assertRaisesRegex(ValueError, "Recorder counter state changed"):
            await self.apply()
        self.probe.close.assert_awaited_once()
        self.store.async_save.assert_not_awaited()

    async def test_monotonic_recorder_advance_seeds_latest_values(self):
        def probe():
            role = next(iter(self.observed))
            state, stamp, stats_state, total, stats_stamp = self.observed[role]
            self.observed[role] = (state + 1, stamp + 1, stats_state, total, stats_stamp)

        self.probe.read.side_effect = probe
        await self.apply()
        for role, observed in self.observed.items():
            self.assertEqual(self.stored[role], observed[0])

    async def test_counter_reset_or_unstamped_jump_is_rejected(self):
        role = next(iter(self.observed))
        state, stamp, stats_state, total, stats_stamp = self.observed[role]
        for changed in ((state - 1, stamp + 1, stats_state, total, stats_stamp),
                        (state + 1, stamp, stats_state, total, stats_stamp),
                        (state, stamp, stats_state, total + 1, stats_stamp)):
            self.observed[role] = changed
            with self.assertRaisesRegex(ValueError, "Recorder counter state changed"):
                await self.apply()
        self.store.async_save.assert_not_awaited()

    async def test_failed_identity_probe_keeps_cloud_entry_and_storage_untouched(self):
        self.probe.read.side_effect = OSError("private diagnostic detail")
        with self.assertLogs(migration.__name__, level="WARNING") as logs:
            with self.assertRaises(OSError):
                await self.apply()
        self.assertIn("Modbus preflight (OSError)", logs.output[0])
        self.assertNotIn("private diagnostic detail", "\n".join(logs.output))
        self.probe.close.assert_awaited_once()
        self.assertEqual(self.entry.data, self.data)
        self.entries.async_update_entry.assert_not_called()
        self.store.async_save.assert_not_awaited()

    async def test_timeout_logs_only_safe_phase_and_stops_before_writing(self):
        for phase in (TimeoutPhase.CONNECT, TimeoutPhase.POWER):
            with self.subTest(phase=phase):
                timeout = migration.ModbusTimeoutError(phase)
                timeout.args = ("private diagnostic detail",)
                self.probe.read.side_effect = timeout
                with self.assertLogs(migration.__name__, level="WARNING") as logs:
                    with self.assertRaises(migration.ModbusTimeoutError):
                        await self.apply()
                self.assertIn(f"Modbus preflight (ModbusTimeoutError: {phase.value})", logs.output[0])
                self.assertNotIn("private diagnostic detail", "\n".join(logs.output))
                self.assertEqual(self.entry.data, self.data)
                self.entries.async_update_entry.assert_not_called()
                self.store.async_save.assert_not_awaited()
        self.assertEqual(self.probe.close.await_count, 2)

    async def test_identity_timeout_retries_on_closed_connection_before_writes(self):
        timeout = migration.ModbusTimeoutError(TimeoutPhase.IDENTITY)
        sample = {"house": 10, "grid": 10, "solar": 0, "battery_power": 0, "soc": 50}
        self.probe.read.side_effect = [timeout, sample]

        async def sleep(delay):
            self.assertEqual(delay, 60)
            self.probe.close.assert_awaited_once()
            self.store.async_save.assert_not_awaited()
            self.entries.async_update_entry.assert_not_called()

        async def activate(entry_id, disabled):
            client, (first, timestamp) = self.hass.data.pop(
                (migration.MIGRATION_PREFLIGHT, entry_id)
            )
            self.assertIs(client, self.probe)
            self.assertIs(first, sample)
            self.assertGreater(timestamp, 0)
            return await self.set_disabled_by(entry_id, disabled)

        self.entries.async_set_disabled_by.side_effect = activate
        with patch.object(migration, "sleep", side_effect=sleep) as wait:
            with self.assertLogs(migration.__name__, level="WARNING") as logs:
                await self.apply()
        wait.assert_awaited_once_with(60)
        self.assertIn("attempt 1 of 3 timed out during identity FC03", logs.output[0])
        self.assertEqual(self.probe.read.await_count, 2)
        self.probe.close.assert_awaited_once()
        self.assertNotIn((migration.MIGRATION_PREFLIGHT, self.entry.entry_id), self.hass.data)

    async def test_repeated_identity_timeout_stops_at_three_attempts(self):
        timeout = migration.ModbusTimeoutError(TimeoutPhase.IDENTITY)
        timeout.args = ("private diagnostic detail",)
        self.probe.read.side_effect = timeout
        with patch.object(migration, "sleep", new_callable=AsyncMock) as wait:
            with self.assertLogs(migration.__name__, level="WARNING") as logs:
                with self.assertRaises(migration.ModbusTimeoutError):
                    await self.apply()
        self.assertEqual([call.args for call in wait.await_args_list], [(60,), (60,)])
        self.assertEqual(self.probe.read.await_count, 3)
        self.assertEqual(self.probe.close.await_count, 3)
        self.assertIn("Modbus preflight (ModbusTimeoutError: identity FC03)", logs.output[-1])
        self.assertNotIn("private diagnostic detail", "\n".join(logs.output))
        self.store.async_save.assert_not_awaited()
        self.entries.async_update_entry.assert_not_called()

    async def test_cancelling_retry_wait_stops_without_writes(self):
        self.probe.read.side_effect = migration.ModbusTimeoutError(TimeoutPhase.IDENTITY)
        waiting = asyncio.Event()

        async def sleep(_delay):
            waiting.set()
            await asyncio.Event().wait()

        with patch.object(migration, "sleep", side_effect=sleep):
            with self.assertLogs(migration.__name__, level="WARNING"):
                task = asyncio.create_task(self.apply())
                await asyncio.wait_for(waiting.wait(), 1)
                with self.assertRaisesRegex(ValueError, "already in progress"):
                    await self.apply()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.probe.read.assert_awaited_once()
        self.store.async_save.assert_not_awaited()
        self.entries.async_update_entry.assert_not_called()

    async def test_late_setup_failure_restores_disabled_cloud_and_removes_store(self):
        self.modes["fail_load"] = True
        with self.assertLogs(migration.__name__, level="WARNING") as logs:
            with self.assertRaisesRegex(migration.ProductionMigrationError, "Cloud entry was restored"):
                await self.apply()
        self.assertIn("local entry setup (RuntimeError)", "\n".join(logs.output))
        self.assertEqual(self.entry.data, self.data)
        self.assertEqual(self.entry.disabled_by, "user")
        self.assertIsNone(self.stored)

    async def test_late_setup_timeout_logs_phase_and_rolls_back(self):
        self.modes["fail_load"] = True

        async def set_disabled_by(entry_id, disabled):
            changed = await self.set_disabled_by(entry_id, disabled)
            if disabled is None:
                raise migration.ModbusTimeoutError(TimeoutPhase.POWER)
            return changed

        self.entries.async_set_disabled_by.side_effect = set_disabled_by
        with self.assertLogs(migration.__name__, level="WARNING") as logs:
            with self.assertRaisesRegex(migration.ProductionMigrationError, "Cloud entry was restored"):
                await self.apply()
        self.assertIn("local entry setup (ModbusTimeoutError: power FC03)", "\n".join(logs.output))
        self.assertEqual(self.entry.data, self.data)
        self.assertEqual(self.entry.disabled_by, "user")
        self.assertIsNone(self.stored)

    async def test_failed_rollback_preserves_seed_and_demands_archive_recovery(self):
        self.modes.update(fail_load=True, fail_unload=True)
        with self.assertRaises(migration.ManualRecoveryRequired):
            await self.apply()
        self.assertIsNotNone(self.stored)
        self.assertEqual(self.entry.data["transport"], "local_modbus")

    async def test_failed_store_remove_demands_archive_recovery(self):
        self.modes["fail_load"] = True
        self.store.async_remove.side_effect = None
        with self.assertRaises(migration.ManualRecoveryRequired):
            await self.apply()
        self.assertEqual(self.entry.data, self.data)
        self.assertIsNotNone(self.stored)

    async def test_active_or_lab_cloud_entry_cannot_use_production_path(self):
        self.entry.disabled_by = None
        with self.assertRaisesRegex(ValueError, "disabled Cloud entry differs"):
            await self.apply()
        self.entry.disabled_by = "user"
        self.entry.unique_id = self.entry.data["device_sn"] = "LAB0000000000001"
        with self.assertRaisesRegex(ValueError, "disabled Cloud entry differs"):
            await self.apply()
        migration.Client.assert_not_called()
