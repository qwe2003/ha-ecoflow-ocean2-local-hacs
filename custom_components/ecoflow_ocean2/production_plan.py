"""Shared, side-effect-free contract for an offline plan and the HA migration."""

from datetime import datetime
import hashlib
import hmac
from ipaddress import IPv4Address, IPv4Network
import json
import math
import re


ENTITY_FIELDS = ("id", "unique_id", "device_id", "config_entry_id", "config_subentry_id", "platform")
DEVICE_FIELDS = ("id", "config_entry_id", "config_subentry_id", "via_device_id")
PRIVATE_LAN = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
COUNTERS = frozenset({
    "pv_produced_energy", "grid_imported_energy", "grid_exported_energy",
    "battery_charged_energy", "battery_discharged_energy", "house_consumed_energy",
})


def fingerprint(value):
    """Hash the canonical plan structure or binding data."""
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def binding_snapshot(entities, devices):
    """Produce canonical binding data independently of registry implementation."""
    return {
        "entities": {
            entry["entity_id"]: {name: entry.get(name) for name in ENTITY_FIELDS}
            for entry in entities
        },
        "devices": {
            entry["id"]: {
                **{name: entry.get(name) for name in DEVICE_FIELDS},
                "identifiers": sorted(list(pair) for pair in entry["identifiers"]),
            }
            for entry in devices
        },
    }


def valid_target(target):
    """Accept only the intended private TCP/502 endpoint."""
    try:
        address = IPv4Address(target["host"])
        return (
            target["host"] == str(address) and any(address in network for network in PRIVATE_LAN)
            and target["port"] == 502 and target["transport"] == "local_modbus"
        )
    except (KeyError, TypeError, ValueError):
        return False


def _is_digest(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def valid_counter(value):
    return type(value) in (float, int) and 0 <= value < math.inf


def validate_plan(plan, reviewed_digest):
    """Reject malformed or edited plans before any HA access."""
    try:
        body = {key: value for key, value in plan.items() if key != "review_sha256"}
        states = plan["registry_disable_states"]
        entities = states["entities"]
        devices = states["devices"]
        captured = datetime.fromisoformat(plan["snapshot_captured_at"])
        counters = plan["initial_energy_counters"]
        snapshots = plan["snapshot_sha256"]
        baseline = plan["review_baseline_sha256"]
        archive = plan["rollback"]
        if (
            plan["format"] != 2 or plan["status"] != "preview_only"
            or plan["production_approved"] is not False or plan["entities_checked"] != 56
            or not isinstance(plan["existing_entry_id"], str) or not plan["existing_entry_id"]
            or not _is_digest(reviewed_digest) or plan["review_sha256"] != reviewed_digest
            or not hmac.compare_digest(fingerprint(body), reviewed_digest)
            or not _is_digest(plan["registry_bindings_sha256"])
            or not _is_digest(plan["cloud_entry_data_sha256"])
            or not _is_digest(archive["archive_sha256"])
            or set(snapshots) != {".storage/core.config_entries", ".storage/core.entity_registry",
                                  ".storage/core.device_registry", "home-assistant_v2.db"}
            or not all(map(_is_digest, snapshots.values()))
            or set(baseline) != {"entities", "devices", "inventory"}
            or not all(map(_is_digest, baseline.values()))
            or not set(snapshots) <= set(archive["required_files_verified"])
            or not {"configuration.yaml", "custom_components/ecoflow_ocean2/manifest.json",
                    "custom_components/ecoflow_ocean2/__init__.py"}
                   <= set(archive["required_files_verified"])
            or not valid_target(plan["target"])
            or captured.utcoffset() is None
            or not isinstance(entities, dict) or len(entities) != 56
            or not isinstance(devices, dict) or len(devices) != 3
            or set(counters) != COUNTERS
            or len({counter["entity_id"] for counter in counters.values()}) != len(COUNTERS)
        ):
            raise ValueError
        for counter in counters.values():
            if (
                counter["entity_id"] not in entities or not counter["entity_id"].startswith("sensor.")
                or not all(valid_counter(counter[key]) for key in (
                    "initial_kwh", "last_updated_ts", "statistics_start_ts",
                    "statistics_state_kwh", "statistics_sum_kwh",
                ))
                or not max(counter["last_updated_ts"], counter["statistics_start_ts"]) <= captured.timestamp()
                or counter["initial_kwh"] < counter["statistics_state_kwh"]
            ):
                raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as err:
        raise ValueError("Invalid or unconfirmed production migration plan") from err
    return captured
