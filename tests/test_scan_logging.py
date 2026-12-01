import asyncio
import unittest
from types import SimpleNamespace

from app.monitoring.adapters.memory_repositories import MemoryProductRepository, MemoryScanBatchRepository
from app.monitoring.application.retry_policy import scan_with_retry
from app.monitoring.application.scan_batches import ScanBatches
from app.monitoring.application.scheduled_scan import HourlyScanRunner
from app.monitoring.domain.models import Product, ProductScanStatus, ScanObservation


def product(id):
    return Product(id, "DE", "amazon", id, "https://www.amazon.de/dp/B0FJ8QL44H", "", "")


class ScanLoggingTests(unittest.IsolatedAsyncioTestCase):
    async def test_batch_and_retry_events_use_the_correct_ids(self):
        release = asyncio.Event()
        attempts = {}

        async def scan(target):
            id = target.id
            attempts[id] = attempts.get(id, 0) + 1
            if id == "first":
                await release.wait()
                if attempts[id] == 1:
                    return ScanObservation(ProductScanStatus.TECHNICAL_FAILURE, error_code="SCAN_TIMEOUT")
            return ScanObservation(ProductScanStatus.HEALTHY)

        async def execute(id):
            observation = await scan_with_retry(SimpleNamespace(scan=scan), product(id))
            return SimpleNamespace(observation=observation, scan=SimpleNamespace(id=f"scan-{id}"))

        repo = MemoryScanBatchRepository()
        runner = HourlyScanRunner(MemoryProductRepository([product(id) for id in ("first", "second", "third")]),
                                  SimpleNamespace(execute=execute), max_concurrency=2)
        batches = ScanBatches(repo, runner)
        with self.assertLogs("app.monitoring.application", level="INFO") as logs:
            first = await batches.start(product_ids=["first", "second"])
            second = await batches.start(product_ids=["third"], enqueue_if_busy=True)
            release.set()
            await asyncio.wait_for(asyncio.shield(batches._task), timeout=3)
        recorded = [(row.event, row.task_id) for row in logs.records if hasattr(row, "event")]
        self.assertIn(("batch_queued", second.id), recorded)
        self.assertLess(recorded.index(("batch_finished", first.id)), recorded.index(("batch_started", second.id)))
        self.assertIn(("batch_finished", second.id), recorded)
        retries = [row for row in logs.records if getattr(row, "event", "") in ("scan_retry", "scan_recovered")]
        self.assertEqual([(row.product_id, row.task_id, row.attempts) for row in retries],
                         [("first", first.id, 1), ("first", first.id, 2)])

    async def test_early_failure_logs_one_attempt(self):
        async def scan(_target):
            return ScanObservation(ProductScanStatus.TECHNICAL_FAILURE, error_code="READY_SELECTOR_MISSING")

        with self.assertLogs("app.monitoring.application.retry_policy", level="WARNING") as logs:
            await scan_with_retry(SimpleNamespace(scan=scan), product("one"))
        row, = logs.records
        self.assertEqual((row.event, row.attempts, row.error_code), ("scan_failed", 1, "READY_SELECTOR_MISSING"))

    async def test_cancellation_logs_attempt_count(self):
        async def scan(_target):
            raise asyncio.CancelledError

        with self.assertLogs("app.monitoring.application.retry_policy", level="WARNING") as logs:
            with self.assertRaises(asyncio.CancelledError):
                await scan_with_retry(SimpleNamespace(scan=scan), product("one"))
        row, = logs.records
        self.assertEqual((row.event, row.attempts, row.product_id), ("scan_failed", 1, "one"))
