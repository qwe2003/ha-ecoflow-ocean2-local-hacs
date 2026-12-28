"""Exercise the client against a loopback Modbus TCP server."""

import asyncio
from errno import ECONNREFUSED
import importlib.util
import struct
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch


_CLIENT_PATH = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "ecoflow_ocean2"
    / "client.py"
)
_SPEC = importlib.util.spec_from_file_location("ecoflow_ocean2_client", _CLIENT_PATH)
client_module = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(client_module)

_SERIAL = "TEST123456789012"
_IDENTITY = bytes.fromhex("00010004") + _SERIAL.encode() + b"\x00\x01\x00\x02"
_POWER = struct.pack(">ffffH", 340.5, -229.25, 1200.75, -561.0, 78)
_EXPECTED = {
    "house": 340.5,
    "grid": -229.25,
    "solar": 1200.75,
    "battery_power": -561.0,
    "soc": 78,
}


class ClientTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.connections = []
        self.handlers = []
        self.alter_next_response = None
        self.close_after_response = False
        patch_sleep = patch.object(client_module, "sleep", new_callable=AsyncMock)
        self.settle = patch_sleep.start()
        self.addCleanup(patch_sleep.stop)
        self.server = await asyncio.start_server(self.handle_connection, "127.0.0.1", 0)
        self.addAsyncCleanup(self.stop_server)
        port = self.server.sockets[0].getsockname()[1]
        self.client = client_module.Client("127.0.0.1", _SERIAL, port)
        self.addAsyncCleanup(self.client.close)

    async def stop_server(self):
        self.server.close()
        await self.server.wait_closed()
        await asyncio.gather(*self.handlers)

    async def handle_connection(self, reader, writer):
        self.handlers.append(asyncio.current_task())
        self.connections.append(writer)
        connection = len(self.connections)
        try:
            while True:
                request = await reader.readexactly(12)
                tid, protocol, length, unit, function, address, count = struct.unpack(
                    ">HHHBBHH", request
                )
                self.assertEqual((protocol, length, unit, function), (0, 6, 1, 3))
                self.requests.append((connection, tid, address, count))
                raw = {(40002, 12): _IDENTITY, (40519, 9): _POWER}[address, count]
                payload = bytes((3, len(raw))) + raw
                response = struct.pack(">HHHB", tid, 0, len(payload) + 1, 1) + payload
                if self.alter_next_response is not None:
                    alter = self.alter_next_response
                    self.alter_next_response = None
                    response = alter(response)
                if response is None:
                    await reader.read()
                    return
                writer.write(response[:4])
                await writer.drain()
                await asyncio.sleep(0)
                writer.write(response[4:])
                await writer.drain()
                if self.close_after_response:
                    self.close_after_response = False
                    return
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    async def test_persistent_reads_serialize_on_one_verified_connection(self):
        self.assertEqual(
            await asyncio.gather(self.client.read(), self.client.read()),
            [_EXPECTED, _EXPECTED],
        )
        self.assertEqual(
            self.requests,
            [(1, 1, 40002, 12), (1, 2, 40519, 9), (1, 3, 40519, 9)],
        )

    async def test_refuses_wrong_identity_before_reading_power(self):
        self.alter_next_response = lambda frame: frame[:13] + b"X" + frame[14:]
        with self.assertRaises(client_module.IdentityError):
            await self.client.read()
        self.assertEqual(self.requests, [(1, 1, 40002, 12)])
        self.settle.assert_not_awaited()
        self.assertEqual(await self.client.read(), _EXPECTED)
        self.assertEqual(self.requests[-2:], [(2, 2, 40002, 12), (2, 3, 40519, 9)])

    async def test_settles_after_identity_only_on_each_new_connection(self):
        requests_at_settle = []

        async def record_settle(delay):
            requests_at_settle.append((delay, self.requests[-1]))

        self.settle.side_effect = record_settle
        self.assertEqual(await self.client.read(), _EXPECTED)
        self.assertEqual(await self.client.read(), _EXPECTED)
        await self.client.close()
        self.assertEqual(await self.client.read(), _EXPECTED)
        self.assertEqual(requests_at_settle, [(1, (1, 1, 40002, 12)), (1, (2, 4, 40002, 12))])
        self.assertEqual(self.requests[-1], (2, 5, 40519, 9))

    async def test_cancellation_during_settle_requires_fresh_identity(self):
        entered_settle = asyncio.Event()
        finish_settle = asyncio.Event()

        async def block_settle(_delay):
            entered_settle.set()
            await finish_settle.wait()

        self.settle.side_effect = block_settle
        pending_read = asyncio.create_task(self.client.read())
        self.addCleanup(pending_read.cancel)
        await asyncio.wait_for(entered_settle.wait(), 1)
        pending_read.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pending_read
        self.assertEqual(self.requests, [(1, 1, 40002, 12)])
        finish_settle.set()
        self.assertEqual(await self.client.read(), _EXPECTED)
        self.assertEqual(self.requests[-2:], [(2, 2, 40002, 12), (2, 3, 40519, 9)])

    async def test_read_failure_reconnects_only_on_next_poll(self):
        self.assertEqual(await self.client.read(), _EXPECTED)
        self.alter_next_response = lambda frame: frame[:1] + b"\x00" + frame[2:]
        with self.assertRaisesRegex(client_module.ModbusError, "header"):
            await self.client.read()
        self.assertEqual(self.requests[-1], (1, 3, 40519, 9))
        self.assertEqual(len(self.connections), 1)
        self.assertEqual(await self.client.read(), _EXPECTED)
        self.assertEqual(self.requests[-2:], [(2, 4, 40002, 12), (2, 5, 40519, 9)])

    async def test_reports_modbus_exception(self):
        self.alter_next_response = (
            lambda frame: frame[:4] + b"\x00\x03\x01\x83\x02"
        )
        with self.assertRaisesRegex(client_module.ModbusError, "exception code 0x02"):
            await self.client.read()

    async def test_connect_timeout_has_safe_phase_and_five_second_budget(self):
        connect = AsyncMock(side_effect=asyncio.TimeoutError("private host details"))
        with patch.object(asyncio, "open_connection", connect), patch.object(
            asyncio, "wait_for", wraps=asyncio.wait_for
        ) as wait_for:
            with self.assertRaisesRegex(client_module.ModbusTimeoutError, "TCP connect") as error:
                await self.client.read()
        self.assertIs(error.exception.phase, client_module.TimeoutPhase.CONNECT)
        self.assertNotIn("private host details", str(error.exception))
        self.assertTrue(error.exception.__suppress_context__)
        self.assertEqual(wait_for.call_args.args[1], 5)
        self.assertEqual(self.requests, [])
        self.settle.assert_not_awaited()

    async def test_identity_timeout_discards_connection_before_power(self):
        self.alter_next_response = lambda _frame: None
        with patch.object(client_module, "_TIMEOUT", 0.1):
            with self.assertRaisesRegex(client_module.ModbusTimeoutError, "identity FC03") as error:
                await self.client.read()
        self.assertIs(error.exception.phase, client_module.TimeoutPhase.IDENTITY)
        self.assertIs(error.exception.stage, client_module.ExchangeStage.HEADER)
        self.assertEqual(len(self.connections), 1)
        self.assertEqual(self.requests, [(1, 1, 40002, 12)])
        self.settle.assert_not_awaited()
        self.assertEqual(await self.client.read(), _EXPECTED)
        self.assertEqual(self.requests[-2:], [(2, 2, 40002, 12), (2, 3, 40519, 9)])

    async def test_identity_timeout_after_header_identifies_pending_payload(self):
        self.alter_next_response = lambda frame: frame[:9]
        with patch.object(client_module, "_TIMEOUT", 0.1):
            with self.assertRaisesRegex(client_module.ModbusTimeoutError, "response payload") as error:
                await self.client.read()
        self.assertIs(error.exception.phase, client_module.TimeoutPhase.IDENTITY)
        self.assertIs(error.exception.stage, client_module.ExchangeStage.PAYLOAD)
        self.assertEqual(self.requests, [(1, 1, 40002, 12)])
        self.settle.assert_not_awaited()

    async def test_power_timeout_discards_connection_before_next_poll(self):
        self.assertEqual(await self.client.read(), _EXPECTED)
        self.alter_next_response = lambda _frame: None
        with patch.object(client_module, "_TIMEOUT", 0.1):
            with self.assertRaisesRegex(client_module.ModbusTimeoutError, "power FC03") as error:
                await self.client.read()
        self.assertIs(error.exception.phase, client_module.TimeoutPhase.POWER)
        self.assertEqual(self.requests[-1], (1, 3, 40519, 9))
        self.assertEqual(len(self.connections), 1)
        self.assertEqual(await self.client.read(), _EXPECTED)
        self.assertEqual(self.requests[-2:], [(2, 4, 40002, 12), (2, 5, 40519, 9)])

    async def test_close_releases_connection(self):
        self.assertEqual(await self.client.read(), _EXPECTED)
        await self.client.close()
        await self.client.close()
        self.assertEqual(await self.client.read(), _EXPECTED)
        self.assertEqual(self.requests[-2:], [(2, 3, 40002, 12), (2, 4, 40519, 9)])

    async def test_scheduled_read_reconnects_without_using_idle_closed_socket(self):
        self.assertEqual(await self.client.read(), _EXPECTED)
        reader, _ = self.client._connection
        self.connections[0].close()
        await self.connections[0].wait_closed()
        self.assertEqual(await asyncio.wait_for(reader.read(1), 1), b"")
        self.assertEqual(await self.client.read(), _EXPECTED)
        self.assertEqual(
            self.requests,
            [(1, 1, 40002, 12), (1, 2, 40519, 9), (2, 3, 40002, 12), (2, 4, 40519, 9)],
        )

    async def test_incomplete_response_ends_poll_and_reports_where_peer_closed(self):
        self.assertEqual(await self.client.read(), _EXPECTED)
        self.alter_next_response = lambda frame: frame[:9]
        self.close_after_response = True
        with self.assertRaises(client_module.ModbusReadError) as error:
            await self.client.read()
        self.assertEqual(
            error.exception.diagnostic, "peer_closed, power FC03, waiting for response payload"
        )
        self.assertEqual(self.requests[-1], (1, 3, 40519, 9))
        self.assertEqual(len(self.connections), 1)
        self.assertEqual(await self.client.read(), _EXPECTED)
        self.assertEqual(self.requests[-2:], [(2, 4, 40002, 12), (2, 5, 40519, 9)])

    async def test_connect_error_redacts_endpoint(self):
        connect = AsyncMock(side_effect=OSError(ECONNREFUSED, "private endpoint"))
        with patch.object(asyncio, "open_connection", connect):
            with self.assertRaises(client_module.ModbusReadError) as error:
                await self.client.read()
        self.assertEqual(error.exception.diagnostic, "socket_io, TCP connect, ECONNREFUSED")
        self.assertNotIn("private endpoint", str(error.exception))
        self.assertTrue(error.exception.__suppress_context__)

    async def test_close_aborts_transport_when_close_wait_exceeds_deadline(self):
        async def wait_closed():
            await asyncio.Event().wait()

        writer = Mock()
        writer.wait_closed = wait_closed
        self.client._connection = (Mock(), writer)
        with patch.object(client_module, "_CLOSE_TIMEOUT", 0.01):
            await self.client.close()
        writer.close.assert_called_once()
        writer.transport.abort.assert_called_once()
        self.assertIsNone(self.client._connection)

    async def test_accepts_zero_and_full_system_state_of_charge(self):
        await self.client.read()
        for soc in (0, 100):
            with self.subTest(soc=soc):
                self.alter_next_response = (
                    lambda frame: frame[:-2] + struct.pack(">H", soc)
                )
                self.assertEqual((await self.client.read())["soc"], soc)

    async def test_invalid_system_state_of_charge_discards_connection(self):
        await self.client.read()
        self.alter_next_response = lambda frame: frame[:-2] + struct.pack(">H", 101)
        with self.assertRaisesRegex(client_module.ModbusError, "state of charge"):
            await self.client.read()
        self.assertEqual(await self.client.read(), _EXPECTED)
        self.assertEqual(self.requests[-2:], [(2, 4, 40002, 12), (2, 5, 40519, 9)])
