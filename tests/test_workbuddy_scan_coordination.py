import asyncio
import unittest

from app.monitoring.adapters.memory_repositories import MemoryScanBatchRepository
from app.monitoring.api.routes import MonitoringContainer
from app.monitoring.application.scan_batches import ScanBatchRunningError, ScanBatches
from app.monitoring.application.scan_product import ScanInProgressError
from app.monitoring.application.scheduled_scan import HourlyScanRunner


class SharedCoordinationTests(unittest.IsolatedAsyncioTestCase):
    async def test_batch_and_direct_scan_share_one_browser_slot(self):
        state = MonitoringContainer.demo()
        state.scan_product.coordinator.slots = asyncio.Semaphore(1)
        first_started = asyncio.Event()
        direct_started = asyncio.Event()
        release = asyncio.Event()
        original = state.scanner.scan

        async def hold(product):
            if product.id == "DE-001":
                first_started.set()
                await release.wait()
            else:
                direct_started.set()
            return await original(product)

        state.scanner.scan = hold
        batches = ScanBatches(MemoryScanBatchRepository(), HourlyScanRunner(state.products, state.scan_product))
        await batches.start(product_ids=["DE-001"])
        await asyncio.wait_for(first_started.wait(), 2)
        direct = asyncio.create_task(state.scan_product.execute("IT-001"))
        try:
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(direct_started.wait(), 0.1)
        finally:
            release.set()
            await asyncio.wait_for(direct, 2)
            await batches.stop()
        self.assertTrue(direct_started.is_set())

    async def test_waiting_product_blocks_direct_scan_and_batch_overlap(self):
        state = MonitoringContainer.demo()
        release = asyncio.Event()
        original = state.scanner.scan

        async def hold(product):
            await release.wait()
            return await original(product)

        state.scanner.scan = hold
        batches = ScanBatches(MemoryScanBatchRepository(), HourlyScanRunner(state.products, state.scan_product))
        try:
            await batches.start(product_ids=["DE-001"])
            queued = await batches.start(product_ids=["IT-001"], enqueue_if_busy=True)
            self.assertEqual(queued.status, "queued")
            with self.assertRaises(ScanInProgressError):
                await asyncio.wait_for(state.scan_product.execute("IT-001"), timeout=0.2)
            with self.assertRaises(ScanBatchRunningError):
                await batches.start(product_ids=["IT-001", "IT-003"], enqueue_if_busy=True)
        finally:
            release.set()
            task = batches._task
            if task:
                await asyncio.wait_for(asyncio.shield(task), timeout=3)
        self.assertEqual((await batches.get(queued.id))[0].status, "finished")
        await state.scan_product.execute("IT-001")
