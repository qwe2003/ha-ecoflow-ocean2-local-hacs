"""Configure local OCEAN 2 polling from the Home Assistant UI."""

from __future__ import annotations

import asyncio
from ipaddress import ip_address
import json
import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.helpers import selector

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
    _production_task: asyncio.Task[str] | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Validate the form without opening a device connection."""
        entries = self.hass.config_entries.async_entries(DOMAIN)
        if len(entries) == 1 and entries[0].disabled_by and "device_sn" in entries[0].data:
            candidate = entries[0]
            serial = candidate.data["device_sn"]
            if isinstance(serial, str) and serial.startswith("LAB"):
                self._legacy = candidate
                return await self.async_step_migration()
            if candidate.disabled_by == "user":
                self._legacy = candidate
                return await self.async_step_production_migration()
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

    async def async_step_production_migration(self, user_input=None):
        """Review the private JSON plan against the disabled Cloud entry."""
        from .production_migration import async_preview_production

        errors = {}
        if user_input is not None:
            try:
                plan = json.loads(user_input["review_plan"])
                digest = user_input["review_digest"].strip()
                await async_preview_production(self.hass, self._legacy, plan, digest)
            except (ValueError, RuntimeError, OSError):
                errors["base"] = "production_migration_invalid"
            else:
                self._production_review = (plan, digest)
                return await self.async_step_confirm_production_migration()
        return self.async_show_form(
            step_id="production_migration",
            errors=errors,
            data_schema=vol.Schema({
                vol.Required("review_plan"): selector.TextSelector(
                    selector.TextSelectorConfig(multiline=True)
                ),
                vol.Required("review_digest"): str,
            }),
        )

    async def async_step_confirm_production_migration(self, user_input=None):
        """Apply only the plan explicitly confirmed for the current entry."""
        plan, digest = self._production_review
        errors = {}
        if user_input is not None:
            if not user_input["apply_migration"]:
                return self.async_abort(reason="migration_cancelled")
            phrase = user_input["confirmation"].strip()
            if phrase != f"MIGRATE {digest}":
                errors["confirmation"] = "production_migration_confirmation"
            else:
                if self._production_task is None:
                    self._production_task = self.hass.async_create_task(
                        self._async_apply_production(phrase)
                    )
                return await self.async_step_apply_production_migration()
        counters = plan["initial_energy_counters"]
        return self.async_show_form(
            step_id="confirm_production_migration",
            errors=errors,
            description_placeholders={
                "target": f"{plan['target']['host']}:{plan['target']['port']}",
                "digest": digest,
                "summary": ", ".join(
                    f"{counter['entity_id']} = {counter['initial_kwh']} kWh"
                    for counter in counters.values()
                ),
            },
            data_schema=vol.Schema({
                vol.Required("apply_migration", default=False): bool,
                vol.Optional("confirmation", default=""): str,
            }),
        )

    async def _async_apply_production(self, phrase: str) -> str:
        """Return the migration outcome for the progress dialog."""
        from .production_migration import (
            ManualRecoveryRequired, async_apply_production,
        )

        plan, digest = self._production_review
        try:
            await async_apply_production(
                self.hass, self._legacy, plan, digest, confirmation=phrase
            )
        except ManualRecoveryRequired:
            return "production_migration_rollback_required"
        except (ValueError, RuntimeError, OSError):
            return "production_migration_failed"
        return "production_migration_complete"

    async def async_step_apply_production_migration(self, user_input=None):
        """Let Home Assistant own the task while confirmation is in progress."""
        task = self._production_task
        assert task is not None
        if not task.done():
            return self.async_show_progress(
                step_id="apply_production_migration",
                progress_action="apply_production_migration",
                progress_task=task,
            )
        return self.async_show_progress_done(next_step_id="production_migration_result")

    async def async_step_production_migration_result(self, user_input=None):
        """Report the completed migration outcome."""
        task = self._production_task
        assert task is not None
        if task.cancelled():
            return self.async_abort(reason="migration_cancelled")
        return self.async_abort(reason=task.result())
