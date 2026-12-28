"""Derive cumulative energy counters from Modbus power samples."""

from __future__ import annotations

import math
from collections.abc import Mapping


ENERGY_KEYS = (
    "pv_produced_energy",
    "grid_imported_energy",
    "grid_exported_energy",
    "battery_charged_energy",
    "battery_discharged_energy",
    "house_consumed_energy",
)

_GRID_DEADBAND_W = 30
_MAX_GAP_SECONDS = 120
_WATT_SECONDS_PER_KWH = 3_600_000


def valid_battery_capacity(value: object) -> bool:
    """Return whether a configured capacity is positive and finite."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 < value < math.inf
    )


def estimate_battery_energy(capacity_kwh: float, soc: int | float) -> float:
    """Estimate stored kWh from a validated system SOC and capacity."""
    return capacity_kwh * (soc / 100)


class EnergyLedger:
    """Track nonnegative kWh totals with an in-memory integration baseline."""

    def __init__(self, initial: Mapping[str, float]) -> None:
        self._totals = {key: initial.get(key, 0.0) for key in ENERGY_KEYS}
        if any(total < 0 or not math.isfinite(total) for total in self._totals.values()):
            raise ValueError("Initial energy totals must be finite and nonnegative")
        self._last_point: tuple[float, tuple[float, ...]] | None = None

    def update(
        self, sample: Mapping[str, float], timestamp: float
    ) -> dict[str, float]:
        """Integrate a valid power sample and return the current kWh totals."""
        solar = sample.get("solar", math.nan)
        grid = sample.get("grid", math.nan)
        battery = sample.get("battery_power", math.nan)
        house = sample.get("house", math.nan)
        if not all(map(math.isfinite, (timestamp, solar, grid, battery, house))):
            self.gap()
            return self._totals.copy()

        if abs(grid) < _GRID_DEADBAND_W:
            grid = 0.0
        powers = (
            max(solar, 0.0),
            max(grid, 0.0),
            max(-grid, 0.0),
            max(battery, 0.0),
            max(-battery, 0.0),
            max(house, 0.0),
        )

        if self._last_point is not None:
            previous_time, previous_powers = self._last_point
            elapsed = timestamp - previous_time
            if elapsed <= 0:
                return self._totals.copy()
            if elapsed <= _MAX_GAP_SECONDS:
                weight = elapsed / (2 * _WATT_SECONDS_PER_KWH)
                for key, before, now in zip(ENERGY_KEYS, previous_powers, powers):
                    self._totals[key] += before * weight + now * weight

        self._last_point = (timestamp, powers)
        return self._totals.copy()

    def gap(self) -> None:
        """Discard the last sample so the next update starts a new interval."""
        self._last_point = None
