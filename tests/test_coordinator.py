"""Verify snapshot availability using synthetic reads and a controlled clock."""

import importlib
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from typing import Generic, TypeVar
import unittest
from unittest.mock import AsyncMock, Mock, patch


_T = TypeVar("_T")
_PACKAGE = "_ocean2_coordinator_test"
_COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "ecoflow_ocean2"


class _CoordinatorBase(Generic[_T]):
    """Provide the coordinator interface used by the component under test."""

    def __init__(self, hass, *_args, **_kwargs):
        self.hass = hass
        self.data = None
        self.last_update_success = True
        self.async_update_listeners = Mock()


class _UpdateFailed(Exception):
    pass


def _import_coordinator():
    package = ModuleType(_PACKAGE)
    package.__path__ = [str(_COMPONENT)]
    modules = {
        _PACKAGE: package,
        "homeassistant.config_entries": SimpleNamespace(ConfigEntry=object),
        "homeassistant.const": SimpleNamespace(CONF_HOST="host"),
        "homeassistant.core": SimpleNamespace(HomeAssistant=object, callback=lambda fn: fn),
        "homeassistant.helpers.event": SimpleNamespace(async_call_later=Mock()),
        "homeassistant.helpers.storage": SimpleNamespace(Store=Mock()),
        "homeassistant.helpers.update_coordinator": SimpleNamespace(
            DataUpdateCoordinator=_CoordinatorBase,
            UpdateFailed=_UpdateFailed,
        ),
    }
    with patch.dict(sys.modules, modules):
        coordinator = importlib.import_module(f"{_PACKAGE}.coordinator")
        client = importlib.import_module(f"{_PACKAGE}.client")
        return coordinator, client.TimeoutPhase


coordinator_module, TimeoutPhase = _import_coordinator()

_SYSTEM_SAMPLE = {
    "house": 400,
    "grid": 100,
    "solar": 500,
    "battery_power": 200,
    "soc": 25,
}
_ESTIMATE = coordinator_module.ESTIMATED_REMAINING_ENERGY


class Ocean2CoordinatorTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 1_000.0
        self.cancel_expiry = Mock()
        self.schedule = Mock(return_value=self.cancel_expiry)
        self.store = SimpleNamespace(
            async_load=AsyncMock(return_value=None), async_save=AsyncMock()
        )
        self.client = SimpleNamespace(
            read=AsyncMock(side_effect=lambda: dict(_SYSTEM_SAMPLE)),
            read_auxiliary=AsyncMock(),
        )
        mocks = patch.multiple(
            coordinator_module,
            Store=Mock(return_value=self.store),
            monotonic=lambda: self.now,
            async_call_later=self.schedule,
        )
        mocks.start()
        self.addCleanup(mocks.stop)

    async def setup_coordinator(self, *, initial_sample=None, **data):
        entry = SimpleNamespace(entry_id="fixture", data=data)
        coordinator = coordinator_module.Ocean2Coordinator(
            object(), entry, self.client, initial_sample=initial_sample
        )
        await coordinator.restore_energy()
        return coordinator

    async def test_preflight_seeds_first_refresh_and_runtime_polls_same_client(self):
        baseline = {key: 100.0 for key in coordinator_module.ENERGY_KEYS}
        self.store.async_load.return_value = baseline
        coordinator = await self.setup_coordinator(
            initial_sample=(dict(_SYSTEM_SAMPLE, soc=22), self.now - 4),
            migrated_energy_floor=baseline,
        )
        coordinator.data = await coordinator._async_update_data()
        self.client.read.assert_not_awaited()
        self.store.async_save.assert_awaited_once_with(baseline)
        self.assertEqual(self.schedule.call_args.args[1], 116)
        self.assertEqual(coordinator.current_value("soc"), 22)

        self.now += 60
        coordinator.data = await coordinator._async_update_data()
        self.client.read.assert_awaited_once()
        self.assertEqual(coordinator.current_value("soc"), 25)

    async def test_expired_preflight_sample_fails_without_read_or_save(self):
        coordinator = await self.setup_coordinator(
            initial_sample=(dict(_SYSTEM_SAMPLE), self.now - 120)
        )
        with self.assertRaises(_UpdateFailed):
            await coordinator._async_update_data()
        self.client.read.assert_not_awaited()
        self.store.async_save.assert_not_awaited()

    async def test_estimate_uses_only_system_soc_and_configured_capacity(self):
        coordinator = await self.setup_coordinator(battery_capacity_kwh=10)
        coordinator.data = await coordinator._async_update_data()
        self.assertEqual(coordinator.current_value("soc"), 25)
        self.assertEqual(coordinator.current_value(_ESTIMATE), 2.5)
        self.client.read_auxiliary.assert_not_awaited()

    async def test_no_estimate_without_configured_capacity(self):
        coordinator = await self.setup_coordinator()
        coordinator.data = await coordinator._async_update_data()
        self.assertEqual(coordinator.current_value("soc"), 25)

    async def test_migrated_counters_fail_closed_below_reviewed_floor(self):
        baseline = {key: 100.0 for key in coordinator_module.ENERGY_KEYS}
        with self.assertRaisesRegex(ValueError, "reviewed starting values"):
            await self.setup_coordinator(migrated_energy_floor=baseline)
        self.store.async_load.return_value = {key: 10.0 for key in baseline}
        with self.assertRaisesRegex(ValueError, "reviewed starting values"):
            await self.setup_coordinator(migrated_energy_floor=baseline)
        self.store.async_load.return_value = {key: 110.0 for key in baseline}
        coordinator = await self.setup_coordinator(migrated_energy_floor=baseline)
        coordinator.data = await coordinator._async_update_data()
        self.assertTrue(all(coordinator.current_value(key) == 110.0 for key in baseline))
        self.assertNotIn(_ESTIMATE, coordinator.data)

    async def test_expiry_counts_from_modbus_read_and_notifies_listeners(self):
        async def save_with_delay(_totals):
            self.now += 20

        coordinator = await self.setup_coordinator(battery_capacity_kwh=10)
        self.store.async_save.side_effect = save_with_delay
        coordinator.data = await coordinator._async_update_data()
        _, delay, expiry = self.schedule.call_args.args
        self.assertEqual(delay, 100)

        self.now = 1_119.99
        self.assertEqual(coordinator.current_value(_ESTIMATE), 2.5)
        self.now = 1_120
        self.assertIsNone(coordinator.current_value("soc"))
        self.assertIsNone(coordinator.current_value(_ESTIMATE))
        expiry(None)
        coordinator.async_update_listeners.assert_called_once_with()

    async def test_snapshot_that_expires_before_publication_stays_unavailable(self):
        async def save_with_delay(_totals):
            self.now += 120

        coordinator = await self.setup_coordinator(battery_capacity_kwh=10)
        self.store.async_save.side_effect = save_with_delay
        coordinator.data = await coordinator._async_update_data()
        self.assertIsNone(coordinator.current_value(_ESTIMATE))
        self.schedule.assert_not_called()

    async def test_failure_invalidates_sample_and_recovery_publishes_new_soc(self):
        coordinator = await self.setup_coordinator(battery_capacity_kwh=10)
        coordinator.data = await coordinator._async_update_data()

        self.client.read.side_effect = OSError("test read failure")
        with self.assertRaises(_UpdateFailed):
            await coordinator._async_update_data()
        self.cancel_expiry.assert_called_once_with()
        self.assertIsNone(coordinator.current_value(_ESTIMATE))
        self.assertIsNone(coordinator.current_value("soc"))

        self.client.read.side_effect = None
        self.client.read.return_value = dict(_SYSTEM_SAMPLE, soc=0)
        coordinator.data = await coordinator._async_update_data()
        self.assertEqual(coordinator.current_value("soc"), 0)
        self.assertEqual(coordinator.current_value(_ESTIMATE), 0)

    async def test_timeout_exposes_safe_phase_to_home_assistant(self):
        coordinator = await self.setup_coordinator()
        for phase in TimeoutPhase:
            with self.subTest(phase=phase):
                timeout = coordinator_module.ModbusTimeoutError(phase)
                timeout.args = ("private diagnostic detail",)
                self.client.read.side_effect = timeout
                with self.assertRaisesRegex(_UpdateFailed, f"Modbus timeout during {phase.value}") as error:
                    await coordinator._async_update_data()
                self.assertNotIn("private diagnostic detail", str(error.exception))
                self.assertTrue(error.exception.__suppress_context__)
        self.store.async_save.assert_not_awaited()

    async def test_every_failed_poll_logs_fixed_code_and_phase(self):
        coordinator = await self.setup_coordinator()
        self.client.read.side_effect = OSError("private endpoint and response")
        with self.assertLogs(coordinator_module.__name__, level="WARNING") as logs:
            for _ in range(2):
                with self.assertRaisesRegex(_UpdateFailed, "io_error, telemetry read"):
                    await coordinator._async_update_data()
                coordinator.last_update_success = False
        self.assertEqual(len(logs.output), 2)
        self.assertTrue(all("io_error, telemetry read" in line for line in logs.output))
        self.assertNotIn("private endpoint and response", "\n".join(logs.output))
