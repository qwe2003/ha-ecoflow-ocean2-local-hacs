"""Exercise coordinator shutdown while a synthetic read is in flight."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from test_coordinator import coordinator_module, _SYSTEM_SAMPLE, _UpdateFailed


class ShutdownTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()

        async def read():
            self.started.set()
            await self.release.wait()
            return dict(_SYSTEM_SAMPLE)

        self.client = SimpleNamespace(read=AsyncMock(side_effect=read), close=AsyncMock())
        self.cancel = Mock()
        self.store = SimpleNamespace(async_load=AsyncMock(return_value=None), async_save=AsyncMock())
        self.patch = patch.multiple(
            coordinator_module,
            Store=Mock(return_value=self.store),
            async_call_later=Mock(return_value=self.cancel),
            monotonic=lambda: 1000.0,
        )
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.coordinator = coordinator_module.Ocean2Coordinator(
            object(), SimpleNamespace(entry_id="fixture", data={}), self.client
        )
        await self.coordinator.restore_energy()

    async def test_close_waits_for_read_and_prevents_later_poll(self):
        reading = asyncio.create_task(self.coordinator._async_update_data())
        await self.started.wait()
        closing = asyncio.create_task(self.coordinator.async_close())
        await asyncio.sleep(0)
        self.assertFalse(closing.done())
        self.client.close.assert_not_awaited()
        self.release.set()
        await reading
        await closing
        self.client.close.assert_awaited_once()
        self.cancel.assert_called_once()
        self.assertFalse(self.coordinator.sample_is_fresh)
        with self.assertRaises(_UpdateFailed):
            await self.coordinator._async_update_data()
        self.client.read.assert_awaited_once()

    async def test_close_before_poll_never_opens_connection(self):
        await self.coordinator.async_close()
        with self.assertRaises(_UpdateFailed):
            await self.coordinator._async_update_data()
        self.client.read.assert_not_awaited()
        self.client.close.assert_awaited_once()
