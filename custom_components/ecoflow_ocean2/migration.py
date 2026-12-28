"""Explicit, reversible migration helper for the local OCEAN 2 integration.

This module deliberately does not perform discovery or connect to a device.  A
caller must pass ``confirm=True`` to apply the already validated dry run.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.helpers.entity_registry import async_get
from homeassistant.helpers.storage import Store

import math
from homeassistant.const import CONF_HOST, CONF_PORT
from .const import CONF_SERIAL_NUMBER, CONF_TRANSPORT, LOCAL_MODBUS

_DOMAIN = "ecoflow_ocean2"
_STORE_VERSION = 1
_ENERGY_KEYS = (
    "pv_produced_energy", "grid_imported_energy", "grid_exported_energy",
    "battery_charged_energy", "battery_discharged_energy", "house_consumed_energy",
)


def _check_totals(totals: Mapping[str, Any]) -> dict[str, float]:
    if set(totals) != set(_ENERGY_KEYS):
        raise ValueError("totals must contain exactly the six energy counters")
    result = {key: float(totals[key]) for key in _ENERGY_KEYS}
    if any(not math.isfinite(value) or value < 0 for value in result.values()):
        raise ValueError("energy totals must be non-negative")
    return result


async def async_migrate_local(
    hass: Any, entry: Any, host: str, port: int, serial: str, totals: Mapping[str, Any], *, confirm: bool = False
) -> dict[str, Any]:
    """Plan or apply migration of one disabled cloud v1 entry to local Modbus.

    With the default ``confirm=False`` this is a side-effect-free dry run.  The
    result contains counts and status only; it never includes credentials.
    """
    if entry.version != 1 or entry.domain != _DOMAIN or entry.disabled_by is None:
        raise ValueError("entry must be a disabled EcoFlow cloud entry")
    if entry.data.get("device_sn") != serial or not serial.startswith("LAB") or len(serial)!=16 or entry.unique_id != serial:
        raise ValueError("entry must contain the matching lab device_sn")
    if not isinstance(host, str) or host != "127.0.0.1":
        raise ValueError("local migration requires loopback host")
    if not isinstance(port, int) or not 1 <= port <= 65535 or not isinstance(serial, str) or not serial:
        raise ValueError("invalid local endpoint")
    checked_totals = _check_totals(totals)
    registry = async_get(hass)
    entities = [e for e in registry.entities.values() if e.config_entry_id == entry.entry_id]
    inversions = [e for e in registry.entities.values() if e.platform == "energy"
                  and e.device_id in {x.device_id for x in entities if x.device_id}
                  and e.unique_id.startswith("energy_power_battery_inverted_")]
    if len(entities) != 55 or len(inversions) != 1 or any(
        e.platform != _DOMAIN or not e.unique_id.startswith(serial + "_") for e in entities
    ) or not {serial + "_" + key for key in _ENERGY_KEYS}.issubset({e.unique_id for e in entities}):
        raise ValueError("expected exactly 56 EcoFlow entities")
    integration_entities = [e for e in entities if e.disabled_by == "integration"]
    if len(integration_entities) != 11:
        raise ValueError("expected exactly 11 integration-disabled entities")
    result = {"status": "dry_run" if not confirm else "migrated", "entities": 56,
              "integration_disabled": 11, "energy_inversion": 1,
              "store": f"{_DOMAIN}.energy.{entry.entry_id}"}
    store = Store(hass, _STORE_VERSION, result["store"])
    old_totals = await store.async_load()
    if old_totals is not None:
        raise ValueError("Existing local energy store")
    if not confirm:
        return result

    # Verify a working endpoint before mutating HA. A failed probe leaves
    # even a partially disabled fixture untouched.
    from .client import Client
    probe = Client(host, serial, port)
    try:
        await probe.read()
    finally:
        await probe.close()
    old_data, old_disabled = dict(entry.data), entry.disabled_by
    try:
        await store.async_save(checked_totals)
        hass.config_entries.async_update_entry(
            entry, data={CONF_SERIAL_NUMBER: serial, CONF_HOST: host, CONF_PORT: port,
                         CONF_TRANSPORT: LOCAL_MODBUS, "lab_auxiliary": True}
        )
        await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
        if entry.state.value != "loaded":
            raise RuntimeError("Local setup failed")
    except BaseException:
        # Restore the entry; the store is restored to its prior value where possible.
        hass.config_entries.async_update_entry(entry, data=old_data)
        await hass.config_entries.async_set_disabled_by(entry.entry_id, old_disabled)
        if old_totals is None:
            await store.async_remove()
        else:
            await store.async_save(old_totals)
        raise
    return result
