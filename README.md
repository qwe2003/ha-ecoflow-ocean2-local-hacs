# EcoFlow OCEAN 2 Local

Experimental Home Assistant integration for read-only local Modbus TCP
measurements. The integration uses the `ecoflow_ocean2` domain. Installing it
replaces any existing integration with that domain, including the cloud
integration. Back up Home Assistant before changing an existing installation.

## Status

Version 0.4.1a2 is an isolated-lab alpha. The local reader and HA integration
have been tested with a simulator. A short read-only hardware test established
that the system register block responds. Production migration and independent
energy acceptance remain incomplete. The migration wizard accepts only LAB
serial numbers and loopback endpoints. Do not install this alpha over a
production cloud entry.

## HACS

In Home Assistant 2026.11 and newer, open **Settings → Marketplace → Add
from link** and enter
`https://github.com/qwe2003/ha-ecoflow-ocean2-local-hacs`. Connect GitHub
when prompted. Select the integration, enable prereleases if needed, and
install in a disposable HA instance. Restart if requested, then use
**Settings → Devices & services → Add integration**. Use a simulator endpoint
and its matching 16-character serial for lab tests.

On older HA versions, HACS used **Custom repositories** in its three-dot
menu. This package currently targets the tested HA 2026.12.2 release.

## Data access

The client verifies identity at register 40002 and reads the system block
40519 with Modbus function 03, unit 1, every 60 seconds. It exposes house,
grid, solar and battery power and system state of charge. Directional energy
counters integrate valid power intervals and skip gaps longer than 120
seconds. Optional remaining battery energy is an estimate based on a
configured capacity. There are no device-control commands.

## Development

Run `python3 -m unittest discover -s tests -v` with Python 3.12. Tests use
synthetic data and loopback connections. Run `python3 package.py` followed
by `python3 validate_release.py` to validate the manual archive.
The CI workflow runs tests, Hassfest and HACS validation.

This is an independent implementation. Protocol references include
[MaxGrmm](https://github.com/MaxGrmm/EF-PowerOcean-TcpModbus) and
[balloobbot](https://github.com/balloobbot/home-assistant-ecoflow-modbus).
There is no affiliation with EcoFlow. Never upload HA backups, credentials,
serial numbers or private telemetry to this repository.
