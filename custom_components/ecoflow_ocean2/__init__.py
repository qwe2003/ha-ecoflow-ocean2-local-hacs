"""Set up read-only local EcoFlow OCEAN 2 polling."""

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError

from .client import Client
from .const import (
    CONF_SERIAL_NUMBER, CONF_TRANSPORT, DEFAULT_PORT, LOCAL_MODBUS,
    MIGRATION_PREFLIGHT,
)
from .coordinator import Ocean2Coordinator

_LOGGER = logging.getLogger(__name__)
_PLATFORMS = (Platform.SENSOR, Platform.BINARY_SENSOR)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up a config entry created by the local config flow."""
    if entry.data.get(CONF_TRANSPORT) != LOCAL_MODBUS:
        raise ConfigEntryError(
            "This config entry is not a local Modbus entry. "
            "Use a separate Home Assistant test instance for the local alpha."
        )

    preflight = hass.data.pop((MIGRATION_PREFLIGHT, entry.entry_id), None)
    if preflight is None:
        client = Client(
            entry.data[CONF_HOST],
            entry.data[CONF_SERIAL_NUMBER],
            port=entry.data.get(CONF_PORT, DEFAULT_PORT),
        )
        initial_sample = None
    else:
        client, initial_sample = preflight
    coordinator = None
    try:
        coordinator = Ocean2Coordinator(
            hass, entry, client, initial_sample=initial_sample
        )
        await coordinator.restore_energy()
        await coordinator.async_config_entry_first_refresh()
        entry.runtime_data = coordinator
        await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)
    except BaseException:
        if coordinator is None:
            await client.close()
        else:
            await coordinator.async_close()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload the sensors and release the Modbus connection."""
    if not await hass.config_entries.async_unload_platforms(entry, _PLATFORMS):
        return False
    await entry.runtime_data.async_close()
    return True


async def async_migrate_entry(_hass: HomeAssistant, _entry: ConfigEntry) -> bool:
    """Reject config entry versions that this alpha cannot load."""
    _LOGGER.error(
        "Config entry migration is unavailable. "
        "Use a separate Home Assistant test instance for the local alpha."
    )
    return False
