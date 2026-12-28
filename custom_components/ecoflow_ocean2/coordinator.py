"""Poll and expire local EcoFlow OCEAN 2 measurements."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
import logging
from math import isfinite
from time import monotonic
from typing import Union

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import Client, IdentityError, ModbusError, ModbusReadError, ModbusTimeoutError
from .const import (
    CONF_BATTERY_CAPACITY_KWH,
    CONF_MIGRATED_ENERGY_FLOOR,
    DOMAIN,
    ESTIMATED_REMAINING_ENERGY,
    MAX_SAMPLE_AGE,
    MEASUREMENT_KEYS,
    POLL_INTERVAL,
    SOC,
)
from .energy import (
    ENERGY_KEYS,
    EnergyLedger,
    estimate_battery_energy,
    valid_battery_capacity,
)
from .production_plan import valid_counter

_LOGGER = logging.getLogger(__name__)


def _validate_sample(data: dict[str, int | float]) -> None:
    """Require a complete set of finite measurements."""
    for key in MEASUREMENT_KEYS:
        value = data.get(key)
        if type(value) not in (int, float) or not isfinite(value):
            raise ValueError(f"Invalid OCEAN 2 measurement: {key}")
    if not 0 <= data[SOC] <= 100:
        raise ValueError("OCEAN 2 state of charge is outside 0–100 percent")


class Ocean2Coordinator(DataUpdateCoordinator[dict[str, Union[int, float]]]):
    """Maintain the local Modbus connection and share one snapshot."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: Client, *,
        initial_sample: tuple[dict[str, int | float], float] | None = None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=POLL_INTERVAL,
        )
        self._client = client
        self._initial_sample = initial_sample
        self._store = Store(hass, 1, f"{DOMAIN}.energy.{entry.entry_id}")
        self._energy_floor = entry.data.get(CONF_MIGRATED_ENERGY_FLOOR)
        self._aux = (
            entry.data.get("lab_auxiliary", False)
            and entry.data.get(CONF_HOST) == "127.0.0.1"
        )
        capacity = entry.data.get(CONF_BATTERY_CAPACITY_KWH)
        self.battery_capacity_kwh = capacity if valid_battery_capacity(capacity) else None
        self._modules = False
        self._extra = {}
        self._lock = asyncio.Lock()
        self._closed = False
        self._last_sample: float | None = None
        self._cancel_expiry: Callable[[], None] | None = None

    async def restore_energy(self):
        saved = await self._store.async_load()
        if saved is not None and set(saved) != set(ENERGY_KEYS):
            raise ValueError("Incomplete energy counters")
        if self._energy_floor is not None and (
            saved is None or set(self._energy_floor) != set(ENERGY_KEYS)
            or any(not valid_counter(saved[key]) or not valid_counter(self._energy_floor[key])
                   or saved[key] < self._energy_floor[key] for key in ENERGY_KEYS)
        ):
            raise ValueError("Migrated energy counters are missing or below their reviewed starting values")
        self._ledger = EnergyLedger(saved or {})

    @property
    def sample_is_fresh(self) -> bool:
        """Return whether the latest successful snapshot is still fresh."""
        return (
            self._last_sample is not None
            and monotonic() - self._last_sample < MAX_SAMPLE_AGE
        )

    def current_value(self, key: str) -> int | float | None:
        """Return a value only while its snapshot is available."""
        if not self.last_update_success or not self.sample_is_fresh or self.data is None:
            return None
        value = self.data.get(key)
        if value is not None and isfinite(value):
            return value
        return None

    @callback
    def _async_expire_sample(self, _now: datetime) -> None:
        """Publish the stale state even if the poll has not completed."""
        self._cancel_expiry = None
        self._last_sample = None
        self.async_update_listeners()

    def _clear_sample_expiry(self) -> None:
        if self._cancel_expiry is not None:
            self._cancel_expiry()
            self._cancel_expiry = None

    async def _async_update_data(self) -> dict[str, int | float]:
        async with self._lock:
            if self._closed:
                raise UpdateFailed("The local OCEAN 2 connection is closed")
            phase = "telemetry read"
            try:
                if self._initial_sample is None:
                    data = await self._client.read()
                    now = monotonic()
                else:
                    phase = "preflight sample validation"
                    data, now = self._initial_sample
                    self._initial_sample = None
                    if monotonic() - now >= MAX_SAMPLE_AGE:
                        raise ValueError("The OCEAN 2 preflight sample expired")
                phase = "sample validation"
                _validate_sample(data)
                phase = "energy accounting"
                totals = self._ledger.update(data, now)
                phase = "energy storage"
                await self._store.async_save(dict(totals))
                phase = "sample publication"
                data.update(totals)
                if self.battery_capacity_kwh is not None:
                    data[ESTIMATED_REMAINING_ENERGY] = estimate_battery_energy(
                        self.battery_capacity_kwh, data[SOC]
                    )
                if self._aux:
                    # Only the synthetic lab opts in. Keep separate block ages.
                    block = self._modules
                    self._modules = not block
                    try:
                        extra = await self._client.read_auxiliary(block)
                        self._extra[block] = (now, extra)
                    except (OSError, asyncio.TimeoutError):
                        self._extra.pop(block, None)
                    for stamp, values in self._extra.values():
                        if now - stamp < MAX_SAMPLE_AGE:
                            data.update(values)
            except (OSError, asyncio.TimeoutError, ValueError) as err:
                self._ledger.gap()
                self._extra.clear()
                self._clear_sample_expiry()
                self._last_sample = None
                if isinstance(err, IdentityError):
                    message = "identity_mismatch, identity FC03"
                elif isinstance(err, ModbusTimeoutError):
                    message = f"Modbus timeout during {err.location}"
                elif isinstance(err, ModbusReadError):
                    message = err.diagnostic
                elif isinstance(err, ModbusError):
                    message = f"modbus_error, {phase}"
                elif isinstance(err, ValueError):
                    message = f"invalid_value, {phase}"
                else:
                    message = f"io_error, {phase}"
                _LOGGER.warning("Local OCEAN 2 poll failed (%s)", message)
                raise UpdateFailed(message) from None
            self._clear_sample_expiry()
            remaining = MAX_SAMPLE_AGE - (monotonic() - now)
            self._last_sample = now if remaining > 0 else None
            if remaining > 0:
                self._cancel_expiry = async_call_later(
                    self.hass, remaining, self._async_expire_sample
                )
            return data

    async def async_close(self) -> None:
        """Close the socket after any in-flight read completes."""
        self._closed = True
        async with self._lock:
            self._clear_sample_expiry()
            self._last_sample = None
            await self._client.close()
