"""Read EcoFlow PowerOcean 2 live values over Modbus TCP."""

from __future__ import annotations

import asyncio
from asyncio import sleep
from contextlib import suppress
from enum import Enum
import math
import struct


_UNIT_ID = 1
_READ_HOLDING_REGISTERS = 3
_IDENTITY_BLOCK = (40002, 12)
_POWER_BLOCK = (40519, 9)
_IDENTITY_PREFIX = bytes.fromhex("00010004")
_TIMEOUT = 5
_CLOSE_TIMEOUT = 3
_IDENTITY_SETTLE_DELAY = 1
_HEADER = struct.Struct(">HHHB")
_REQUEST = struct.Struct(">HHHBBHH")
_POWER = struct.Struct(">ffffH")


class ModbusError(OSError):
    """A malformed or unsuccessful Modbus response."""


class IdentityError(ModbusError):
    """The device identity did not match the configured inverter."""


class TimeoutPhase(Enum):
    """Fixed labels safe to include in timeout diagnostics."""

    CONNECT = "TCP connect"
    IDENTITY = "identity FC03"
    POWER = "power FC03"


class ExchangeStage(Enum):
    """Fixed labels for the pending part of an FC03 exchange."""

    SEND = "request send"
    HEADER = "waiting for MBAP header"
    PAYLOAD = "waiting for response payload"


class ModbusTimeoutError(asyncio.TimeoutError):
    """The connection or a required FC03 request exceeded its deadline."""

    def __init__(self, phase: TimeoutPhase, stage: ExchangeStage | None = None) -> None:
        self.phase = phase
        self.stage = stage
        super().__init__(f"Modbus timeout during {self.location}")

    @property
    def location(self) -> str:
        """Return the safe phase label and, when available, the exchange stage."""
        if self.stage is None:
            return self.phase.value
        return f"{self.phase.value}, {self.stage.value}"


class Client:
    """Keep one verified TCP connection and serialize requests on it."""

    def __init__(self, host: str, serial: str, port: int = 502) -> None:
        self._host = host
        self._port = port
        self._serial = serial.encode("ascii")
        if len(self._serial) != 16:
            raise ValueError("The inverter serial number must be 16 ASCII characters")

        self._connection: tuple[asyncio.StreamReader, asyncio.StreamWriter] | None = None
        self._transaction = 0
        self._lock = asyncio.Lock()

    async def read(self) -> dict[str, float | int]:
        """Read a live sample, verifying the identity on each new connection."""
        async with self._lock:
            phase = TimeoutPhase.POWER
            try:
                if self._connection is None:
                    phase = TimeoutPhase.CONNECT
                    self._connection = await asyncio.wait_for(
                        asyncio.open_connection(self._host, self._port), _TIMEOUT
                    )
                    phase = TimeoutPhase.IDENTITY
                    identity = await self._read_block(*_IDENTITY_BLOCK, phase=phase)
                    if identity[:20] != _IDENTITY_PREFIX + self._serial:
                        raise IdentityError("Unexpected inverter identity")
                    await sleep(_IDENTITY_SETTLE_DELAY)

                phase = TimeoutPhase.POWER
                raw = await self._read_block(*_POWER_BLOCK, phase=phase)
                house, grid, solar, battery_power, soc = _POWER.unpack(raw)
                if not all(map(math.isfinite, (house, grid, solar, battery_power))):
                    raise ModbusError("Non-finite power value")
                if soc > 100:
                    raise ModbusError("System state of charge is outside 0–100 percent")
                return {
                    "house": house,
                    "grid": grid,
                    "solar": solar,
                    "battery_power": battery_power,
                    "soc": soc,
                }
            except asyncio.TimeoutError as err:
                await self._close_connection()
                if isinstance(err, ModbusTimeoutError):
                    raise
                raise ModbusTimeoutError(phase) from None
            except (OSError, asyncio.CancelledError):
                await self._close_connection()
                raise

    async def read_auxiliary(self, modules: bool) -> dict[str, float]:
        """Only for opted-in laboratory tests on an already verified connection."""
        async with self._lock:
            if self._connection is None:
                raise ModbusError("Missing verified connection")
            try:
                if modules:
                    n, first, second = struct.unpack(">HHH", await self._read_block(42081, 3))
                    if n != 2 or max(first, second) > 100:
                        raise ModbusError("Unexpected module data")
                    return {"module_1_soc": first, "module_2_soc": second}
                hz, *pv = struct.unpack(">7f", await self._read_block(40594, 14))
                if not 40 <= hz <= 70 or not all(math.isfinite(x) and x >= 0 for x in pv):
                    raise ModbusError("Invalid frequency or PV data")
                return {"grid_frequency": hz, **{
                    f"pv_string_{i+1}_power": pv[i] * pv[i+3] for i in range(3)
                }}
            except (OSError, asyncio.TimeoutError, asyncio.CancelledError):
                await self._close_connection()
                raise

    async def close(self) -> None:
        """Close the current connection if open."""
        async with self._lock:
            await self._close_connection()

    async def _close_connection(self) -> None:
        if self._connection is None:
            return
        _, writer = self._connection
        self._connection = None
        writer.close()
        with suppress(OSError, asyncio.TimeoutError):
            await asyncio.wait_for(writer.wait_closed(), _CLOSE_TIMEOUT)

    async def _read_block(
        self, address: int, count: int, *, phase: TimeoutPhase | None = None
    ) -> bytes:
        self._transaction = (self._transaction + 1) & 0xFFFF
        byte_count = count * 2
        response_length = 3 + byte_count
        request = _REQUEST.pack(
            self._transaction,
            0,
            6,
            _UNIT_ID,
            _READ_HOLDING_REGISTERS,
            address,
            count,
        )

        stage = ExchangeStage.SEND

        async def exchange() -> bytes:
            nonlocal stage
            assert self._connection is not None
            reader, writer = self._connection
            writer.write(request)
            await writer.drain()
            stage = ExchangeStage.HEADER
            transaction, protocol, length, unit = _HEADER.unpack(
                await reader.readexactly(_HEADER.size)
            )
            if (transaction, protocol, unit) != (self._transaction, 0, _UNIT_ID):
                raise ModbusError("Invalid Modbus TCP header")
            if length not in (3, response_length):
                raise ModbusError("Unexpected Modbus response length")
            stage = ExchangeStage.PAYLOAD
            return await reader.readexactly(length - 1)

        try:
            payload = await asyncio.wait_for(exchange(), _TIMEOUT)
        except asyncio.TimeoutError:
            if phase is None:
                raise
            raise ModbusTimeoutError(phase, stage) from None
        except asyncio.IncompleteReadError as exc:
            raise ModbusError("Incomplete Modbus response") from exc

        if len(payload) == 2 and payload[0] == (_READ_HOLDING_REGISTERS | 0x80):
            raise ModbusError(f"Modbus exception code 0x{payload[1]:02x}")
        if len(payload) != response_length - 1 or payload[:2] != bytes(
            (_READ_HOLDING_REGISTERS, byte_count)
        ):
            raise ModbusError("Invalid FC03 response")
        return payload[2:]
