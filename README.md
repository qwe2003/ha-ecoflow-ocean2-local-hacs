# EcoFlow OCEAN 2 Local

Experimental Home Assistant integration for read-only local Modbus TCP
measurements. The integration uses the `ecoflow_ocean2` domain. Installing it
replaces any existing integration with that domain, including the cloud
integration. Back up Home Assistant before changing an existing installation.

## Status

Version 0.5.0a7 is a locally built migration candidate. Earlier versions ran
in isolated Home Assistant instances with a simulator. Hardware register
responses were checked separately with a 30-minute read-only field test.
Independent energy acceptance remains outstanding.

The migration requires an offline snapshot, a verified rollback archive,
a matching review plan and explicit confirmation in the HA flow. The cutover rechecks Recorder values and seeds the latest verified monotonic
counters. Unsupported legacy measurements remain unavailable. This prerelease has not been
accepted on a production installation. Installing it replaces the integration
with the same domain. Do not install it on production without a maintenance
window and a fresh verified backup.

The confirmed migration displays progress while the device is checked. An
identity FC03 timeout in this check allows up to two retries, with a
60-second wait after closing each failed connection. TCP connect and power
FC03 timeouts, an unexpected identity, and invalid responses stop the check.
Timeout diagnostics distinguish sending a request, waiting for the Modbus
TCP header and waiting for the response payload. They omit addresses,
serial numbers and response data. The migration writes local configuration and energy
seeds after a complete identity and power sample and a second review.
Setup takes over the verified connection and uses that first sample.

The TCP connection and each FC03 request have a five-second timeout. Each
new connection waits one second after identifying the inverter before
the first power request. The runtime polling interval is 60 seconds.
At the start of each poll, a connection with a recorded socket error, EOF,
or closing transport is discarded before reading. The same scheduled
poll opens one new connection and verifies the device identity. A failure
after a request starts ends the poll and the next attempt occurs on the
normal schedule. Each failed poll logs its phase and a diagnostic code
without addresses, serial numbers, or response bytes.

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
