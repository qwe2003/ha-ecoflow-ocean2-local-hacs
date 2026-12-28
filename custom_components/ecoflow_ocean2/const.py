"""Constants for the local EcoFlow OCEAN 2 integration."""

from datetime import timedelta

DOMAIN = "ecoflow_ocean2"
CONF_SERIAL_NUMBER = "serial_number"
CONF_BATTERY_CAPACITY_KWH = "battery_capacity_kwh"
CONF_MIGRATED_ENERGY_FLOOR = "migrated_energy_floor"
CONF_TRANSPORT = "transport"
LOCAL_MODBUS = "local_modbus"
DEFAULT_PORT = 502
POLL_INTERVAL = timedelta(seconds=60)
MAX_SAMPLE_AGE = 120
MIGRATION_PREFLIGHT = f"{DOMAIN}_migration_preflight"

HOUSE = "house"
GRID = "grid"
SOLAR = "solar"
BATTERY_POWER = "battery_power"
SOC = "soc"
ESTIMATED_REMAINING_ENERGY = "estimated_remaining_battery_energy"
MEASUREMENT_KEYS = (HOUSE, GRID, SOLAR, BATTERY_POWER, SOC)
