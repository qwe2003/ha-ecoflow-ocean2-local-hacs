"""Configure local OCEAN 2 polling from the Home Assistant UI."""

from __future__ import annotations

from ipaddress import ip_address
import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT

from .energy import ENERGY_KEYS, valid_battery_capacity
from .migration import async_migrate_local
from .const import (
    CONF_BATTERY_CAPACITY_KWH,
    CONF_SERIAL_NUMBER,
    CONF_TRANSPORT,
    DEFAULT_PORT,
    DOMAIN,
    LOCAL_MODBUS,
)

_FORM_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): vol.All(str, vol.Strip, vol.Length(min=1)),
        vol.Required(CONF_PORT, default=DEFAULT_PORT): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=65535)
        ),
        vol.Required(CONF_SERIAL_NUMBER): vol.All(str, vol.Strip),
        vol.Optional(CONF_BATTERY_CAPACITY_KWH): vol.Coerce(float),
    }
)


class Ocean2ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Create a tagged local config entry."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Validate the form without opening a device connection."""
        entries = self.hass.config_entries.async_entries(DOMAIN)
        if len(entries) == 1 and entries[0].disabled_by and "device_sn" in entries[0].data:
            self._legacy = entries[0]
            return await self.async_step_migration()
        if any(entry.data.get(CONF_TRANSPORT) != LOCAL_MODBUS for entry in entries):
            return self.async_abort(reason="cloud_entry_present")

        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip().lower()
            port = user_input[CONF_PORT]
            serial = user_input[CONF_SERIAL_NUMBER].strip().upper()
            try:
                ip_address(host)
            except ValueError:
                if not re.fullmatch(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*\.?", host):
                    errors[CONF_HOST] = "invalid_host"
            if not re.fullmatch(r"[A-Z0-9]{16}", serial):
                errors[CONF_SERIAL_NUMBER] = "invalid_serial"
            capacity = user_input.get(CONF_BATTERY_CAPACITY_KWH)
            if CONF_BATTERY_CAPACITY_KWH in user_input and not valid_battery_capacity(
                capacity
            ):
                errors[CONF_BATTERY_CAPACITY_KWH] = "invalid_battery_capacity"
            if not errors:
                await self.async_set_unique_id(f"local_{serial}")
                self._abort_if_unique_id_configured()
                if any(
                    entry.data[CONF_HOST] == host
                    and entry.data[CONF_PORT] == port
                    for entry in entries
                ):
                    return self.async_abort(reason="endpoint_configured")

                data = {
                    CONF_HOST: host,
                    CONF_PORT: port,
                    CONF_SERIAL_NUMBER: serial,
                    CONF_TRANSPORT: LOCAL_MODBUS,
                }
                if capacity is not None:
                    data[CONF_BATTERY_CAPACITY_KWH] = capacity
                return self.async_create_entry(
                    title=f"EcoFlow OCEAN 2 Local ({serial[-4:]})", data=data
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(_FORM_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_migration(self, user_input=None):
        """Preview an explicit migration on an isolated loopback fixture."""
        errors = {}
        if user_input is not None:
            self._args = (
                self.hass, self._legacy, "127.0.0.1", user_input[CONF_PORT],
                user_input[CONF_SERIAL_NUMBER].strip().upper(),
                {key: user_input[key] for key in ENERGY_KEYS},
            )
            try:
                await async_migrate_local(*self._args, confirm=False)
            except (ValueError, RuntimeError):
                errors["base"] = "migration_invalid"
            else:
                return await self.async_step_confirm_migration()
        schema = vol.Schema({
            vol.Required(CONF_SERIAL_NUMBER): str,
            vol.Required(CONF_PORT, default=15020): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
            **{vol.Required(key): vol.All(vol.Coerce(float), vol.Range(min=0)) for key in ENERGY_KEYS},
        })
        return self.async_show_form(step_id="migration", data_schema=schema, errors=errors)

    async def async_step_confirm_migration(self, user_input=None):
        """Keep the original config entry instead of creating a second entry."""
        if user_input is not None:
            if not user_input.get("confirm"):
                return self.async_abort(reason="migration_cancelled")
            try:
                await async_migrate_local(*self._args, confirm=True)
            except (ValueError, RuntimeError, OSError):
                return self.async_abort(reason="migration_failed")
            return self.async_abort(reason="migration_complete")
        return self.async_show_form(
            step_id="confirm_migration",
            description_placeholders={"summary": ", ".join(
                f"{key} = {value} kWh" for key, value in self._args[-1].items()
            )},
            data_schema=vol.Schema({vol.Required("confirm", default=False): bool}),
        )
