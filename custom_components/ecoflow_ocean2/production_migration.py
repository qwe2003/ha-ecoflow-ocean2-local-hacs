"""Explicit production cutover for a single disabled entry and a reviewed plan."""

from __future__ import annotations

import asyncio
from asyncio import sleep
from datetime import datetime, timezone
import logging
import re
from time import monotonic

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.db_schema import (
    States, StatesMeta, StatisticsMeta, StatisticsShortTerm,
)
from homeassistant.components.recorder.util import session_scope
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.storage import Store
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from .client import Client, ModbusReadError, ModbusTimeoutError, TimeoutPhase
from .const import (
    CONF_MIGRATED_ENERGY_FLOOR, CONF_SERIAL_NUMBER, CONF_TRANSPORT, DOMAIN,
    LOCAL_MODBUS, MIGRATION_PREFLIGHT, POLL_INTERVAL,
)
from .production_plan import (
    DEVICE_FIELDS, ENTITY_FIELDS, binding_snapshot, fingerprint, valid_counter, validate_plan,
)

_INVERSION_PREFIX = "energy_power_battery_inverted_"
_LOCK = f"{DOMAIN}_production_migration_lock"
_PREFLIGHT_ATTEMPTS = 3
_LOGGER = logging.getLogger(__name__)


class ProductionMigrationError(RuntimeError):
    """The cutover failed and the disabled cloud entry was restored."""


class ManualRecoveryRequired(ProductionMigrationError):
    """Online rollback failed and requires the verified archive."""


def is_production_candidate(entry):
    """Route only an explicitly disabled cloud entry to production review."""
    serial = entry.data.get("device_sn")
    return (
        entry.domain == DOMAIN and entry.version == 1 and entry.disabled_by == "user"
        and not entry.data.get(CONF_TRANSPORT)
        and isinstance(serial, str) and re.fullmatch(r"[A-Z0-9]{16}", serial) is not None
        and not serial.startswith("LAB") and entry.unique_id == serial
    )


def _check_registry(hass, entry, plan, *, disabled):
    registry = er.async_get(hass)
    device_registry = dr.async_get(hass)
    expected = plan["registry_disable_states"]
    expected_entities, expected_devices = expected["entities"], expected["devices"]
    actual_entry_entities = er.async_entries_for_config_entry(registry, entry.entry_id)
    if len(actual_entry_entities) != 55:
        raise ValueError("Unexpected EcoFlow config entry inventory")
    selected = {entity_id: registry.async_get(entity_id) for entity_id in expected_entities}
    if any(entity is None for entity in selected.values()):
        raise ValueError("An expected entity no longer exists")
    inverter = [
        entity for entity in selected.values()
        if entity.platform == "energy" and entity.unique_id.startswith(_INVERSION_PREFIX)
    ]
    if (
        len(inverter) != 1
        or {entity.entity_id for entity in actual_entry_entities} != set(selected) - {inverter[0].entity_id}
        or any(entity.platform != DOMAIN for entity in actual_entry_entities)
    ):
        raise ValueError("Registry roles changed since review")
    for role, counter in plan["initial_energy_counters"].items():
        entity = selected[counter["entity_id"]]
        if entity.unique_id != f"{entry.unique_id}_{role}" or expected_entities[entity.entity_id] is not None:
            raise ValueError("A target energy entity changed or is disabled")
    devices = {device_id: device_registry.async_get(device_id) for device_id in expected_devices}
    if set(devices) != {entity.device_id for entity in selected.values()} or any(
        device is None for device in devices.values()
    ):
        raise ValueError("Expected EcoFlow device registrations changed")
    entities = [
        {"entity_id": entity_id, **{key: getattr(entity, key, None) for key in ENTITY_FIELDS}}
        for entity_id, entity in selected.items()
    ]
    physical = [
        {"identifiers": device.identifiers, **{key: getattr(device, key, None) for key in DEVICE_FIELDS}}
        for device in devices.values()
    ]
    if fingerprint(binding_snapshot(entities, physical)) != plan["registry_bindings_sha256"]:
        raise ValueError("Entity or device identifiers changed since review")

    def allowed_status(expected_status, observed, automatic):
        return observed == expected_status or disabled and expected_status is None and observed == automatic

    if any(
        not allowed_status(expected_entities[entity_id], entity.disabled_by,
                           "device" if entity.platform == "energy" else "config_entry")
        for entity_id, entity in selected.items()
    ) or any(
        not allowed_status(expected_devices[device_id], device.disabled_by, "config_entry")
        for device_id, device in devices.items()
    ):
        raise ValueError("Entity or device activation changed since review")


def _recorder_counters(hass, expected):
    """Read the latest numeric-candidate state and short-term statistic for each role."""
    result = {}
    with session_scope(hass=hass, read_only=True) as db:
        for role, counter in expected.items():
            entity_id = counter["entity_id"]
            state = db.execute(
                select(States.state, States.last_updated_ts).join(StatesMeta)
                .where(StatesMeta.entity_id == entity_id, States.state.not_in(("unavailable", "unknown")))
                .order_by(States.last_updated_ts.desc(), States.state_id.desc()).limit(1)
            ).first()
            statistic = db.execute(
                select(StatisticsShortTerm.state, StatisticsShortTerm.sum, StatisticsShortTerm.start_ts)
                .join(StatisticsMeta)
                .where(StatisticsMeta.statistic_id == entity_id, StatisticsMeta.unit_of_measurement == "kWh")
                .order_by(StatisticsShortTerm.start_ts.desc(), StatisticsShortTerm.id.desc()).limit(1)
            ).first()
            if not state or not statistic:
                raise ValueError("A reviewed counter is missing from Recorder")
            try:
                result[role] = (float(state[0]), state[1], *statistic)
            except (TypeError, ValueError, OverflowError) as err:
                raise ValueError("A current Recorder counter is not numeric") from err
    return result


async def _verify_recorder(hass, plan):
    expected = plan["initial_energy_counters"]
    try:
        recorder = get_instance(hass)
        await recorder.async_block_till_done()
        observed = await recorder.async_add_executor_job(_recorder_counters, hass, expected)
    except (AttributeError, KeyError, SQLAlchemyError) as err:
        raise ValueError("Recorder is unavailable for migration verification") from err
    totals = {}
    for role, counter in expected.items():
        state, stamp, stats_state, total, stats_stamp = observed[role]
        # The cloud can advance between the offline review and the cutover.
        # Reject resets and changes without a newer Recorder timestamp.
        if (
            not all(map(valid_counter, observed[role]))
            or state < counter["initial_kwh"] or stamp < counter["last_updated_ts"]
            or stats_state < counter["statistics_state_kwh"]
            or total < counter["statistics_sum_kwh"] or stats_stamp < counter["statistics_start_ts"]
            or state < stats_state
            or state != counter["initial_kwh"] and stamp == counter["last_updated_ts"]
            or (stats_state != counter["statistics_state_kwh"]
                or total != counter["statistics_sum_kwh"])
               and stats_stamp == counter["statistics_start_ts"]
        ):
            raise ValueError("Recorder counter state changed incompatibly since review")
        totals[role] = state
    return totals


def _check_entry(hass, entry, plan, digest):
    captured = validate_plan(plan, digest)
    entries = hass.config_entries.async_entries(DOMAIN)
    if (
        len(entries) != 1 or entries[0] is not entry or not is_production_candidate(entry)
        or entry.entry_id != plan["existing_entry_id"]
        or captured > datetime.now(timezone.utc)
        or fingerprint(dict(entry.data)) != plan["cloud_entry_data_sha256"]
    ):
        raise ValueError("The disabled Cloud entry differs from the reviewed snapshot")
    _check_registry(hass, entry, plan, disabled=True)


def _store(hass, entry):
    return Store(hass, 1, f"{DOMAIN}.energy.{entry.entry_id}")


def _log_failure(phase, error):
    detail = type(error).__name__
    if isinstance(error, ModbusTimeoutError):
        detail += f": {error.location}"
    elif isinstance(error, ModbusReadError):
        detail += f": {error.diagnostic}"
    _LOGGER.warning("Production migration stopped during %s (%s)", phase, detail)


async def async_preview_production(hass, entry, plan, digest):
    """Verify the entry, registry and Recorder metadata without writing."""
    _check_entry(hass, entry, plan, digest)
    totals = await _verify_recorder(hass, plan)
    if await _store(hass, entry).async_load() is not None:
        raise ValueError("An existing local energy store prevents migration")
    _check_entry(hass, entry, plan, digest)
    return totals


async def _async_preflight(hass, entry, plan, digest, probe):
    """Repeat an identity timeout at the normal polling cadence."""
    for attempt in range(1, _PREFLIGHT_ATTEMPTS + 1):
        try:
            return await probe.read(), monotonic()
        except ModbusTimeoutError as err:
            if err.phase is not TimeoutPhase.IDENTITY or attempt == _PREFLIGHT_ATTEMPTS:
                raise
            await probe.close()
            delay = POLL_INTERVAL.total_seconds()
            _LOGGER.warning(
                "Production Modbus preflight attempt %d of %d timed out during %s. "
                "Retrying in %g seconds",
                attempt, _PREFLIGHT_ATTEMPTS, err.location, delay,
            )
            await sleep(delay)
            _check_entry(hass, entry, plan, digest)


async def async_apply_production(hass, entry, plan, digest, *, confirmation):
    """Apply the exact reviewed plan only after a separate explicit confirmation."""
    if not isinstance(digest, str) or confirmation != f"MIGRATE {digest}":
        raise ValueError("Explicit production confirmation is required")
    lock = hass.data.setdefault(_LOCK, asyncio.Lock())
    if lock.locked():
        raise ValueError("A production migration is already in progress")
    async with lock:
        probe = None
        handoff_key = (MIGRATION_PREFLIGHT, entry.entry_id)
        try:
            phase = "confirmation review"
            try:
                await async_preview_production(hass, entry, plan, digest)
                phase = "Modbus preflight"
                target = plan["target"]
                serial = entry.unique_id
                probe = Client(target["host"], serial, target["port"])
                sample = await _async_preflight(hass, entry, plan, digest, probe)
                phase = "review after Modbus preflight"
                totals = await async_preview_production(hass, entry, plan, digest)
            except Exception as err:
                _log_failure(phase, err)
                raise

            hass.data[handoff_key] = (probe, sample)
            probe = None
            await _async_commit_production(hass, entry, plan, digest, totals)
        finally:
            unclaimed = hass.data.pop(handoff_key, None)
            if unclaimed is not None:
                probe, _ = unclaimed
            if probe is not None:
                await probe.close()


async def _async_commit_production(hass, entry, plan, digest, totals):
    """Persist the reviewed migration or restore the previously disabled entry."""
    old_data, old_disabled = dict(entry.data), entry.disabled_by
    store = _store(hass, entry)
    entry_changed = False
    try:
        phase = "energy store initialization"
        await store.async_save(totals)
        phase = "entry review before setup"
        _check_entry(hass, entry, plan, digest)
        phase = "local entry setup"
        entry_changed = True
        target = plan["target"]
        hass.config_entries.async_update_entry(entry, data={
            CONF_SERIAL_NUMBER: entry.unique_id, CONF_TRANSPORT: LOCAL_MODBUS,
            "host": target["host"], "port": target["port"],
            CONF_MIGRATED_ENERGY_FLOOR: totals,
        })
        enabled = await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
        if not enabled or entry.state.value != "loaded":
            _LOGGER.warning("Local entry setup ended in state %s", entry.state.value)
            raise RuntimeError("Local setup failed")
        phase = "registry check after setup"
        _check_registry(hass, entry, plan, disabled=False)
        phase = "energy store check after setup"
        if await store.async_load() != totals:
            raise RuntimeError("Local startup did not preserve the counter seeds")
    except BaseException as err:
        if not isinstance(err, asyncio.CancelledError):
            _log_failure(phase, err)
        try:
            if entry_changed:
                disabled = await hass.config_entries.async_set_disabled_by(entry.entry_id, old_disabled)
                if not disabled or entry.disabled_by != old_disabled or entry.state.value == "loaded":
                    raise RuntimeError("Could not unload the local entry")
                hass.config_entries.async_update_entry(entry, data=old_data)
            await store.async_remove()
            if await store.async_load() is not None:
                raise RuntimeError("Could not clear the local energy store")
            if entry_changed:
                _check_entry(hass, entry, plan, digest)
        except Exception as rollback_error:
            _LOGGER.warning("Production migration rollback did not finish (%s)",
                            type(rollback_error).__name__)
            raise ManualRecoveryRequired("Restore the verified archive and previous integration code") from rollback_error
        if isinstance(err, asyncio.CancelledError):
            raise
        raise ProductionMigrationError("The disabled Cloud entry was restored") from err
