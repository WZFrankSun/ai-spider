import asyncio
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from app.monitoring.adapters.memory_repositories import MemoryProductRepository, MemoryScanBatchRepository
from app.monitoring.adapters.mysql.engine import create_session_factory, create_sqlalchemy_engine
from app.monitoring.adapters.mysql.models import Base
from app.monitoring.adapters.mysql.repositories import SqlAlchemyScanBatchRepository
from app.monitoring.application.scan_batches import ScanBatchRunningError, ScanBatches
from app.monitoring.application.scheduled_scan import HourlyScanRunner
from app.monitoring.domain.models import Product, ProductScanStatus, ScanObservation
from app.monitoring.domain.scan_batches import ScanBatch, ScanBatchItem


def product(product_id, platform="amazon"):
    return Product(product_id, "DE", platform, product_id, "https://amazon.de/dp/B0FJ8QL44H", "", "")


class ScanBatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_restart_executes_waiting_batch_after_marking_interrupted_batch_failed(self):
        ran = asyncio.Event()

        async def scan(product_id):
            self.assertEqual(product_id, "waiting")
            ran.set()
            return SimpleNamespace(observation=ScanObservation(ProductScanStatus.HEALTHY),
                                   scan=SimpleNamespace(id="new-scan"))

        repo = MemoryScanBatchRepository()
        now = datetime.now(timezone.utc)
        await repo.create(ScanBatch("interrupted", 1, now, requested_product_ids=["old"]))
        await repo.create(ScanBatch("next", 1, now, status="queued", queued_at=now,
                                    requested_product_ids=["waiting"]))
        runner = HourlyScanRunner(MemoryProductRepository([product("waiting")]), SimpleNamespace(execute=scan))
        batches = ScanBatches(repo, runner)
        await batches.recover_interrupted()
        await batches.resume_pending()
        try:
            await asyncio.wait_for(ran.wait(), 2)
        finally:
            await batches.stop()
        self.assertEqual((await batches.get("interrupted"))[0].status, "failed")
        self.assertEqual((await batches.get("next"))[0].status, "finished")

    async def test_queued_batch_starts_automatically_and_keeps_removed_item_result(self):
        release = asyncio.Event()
        done = asyncio.Event()
        visited = []

        async def scan(product_id):
            visited.append(product_id)
            if product_id == "first":
                await release.wait()
            return SimpleNamespace(observation=ScanObservation(ProductScanStatus.HEALTHY),
                                   scan=SimpleNamespace(id=f"scan-{product_id}"))

        class Repository(MemoryScanBatchRepository):
            async def finish(self, task_id, finished_at, error_message=None):
                await super().finish(task_id, finished_at, error_message)
                if self.batches[task_id].requested_product_ids == ["second", "removed"]:
                    done.set()

        products = MemoryProductRepository([product(id) for id in ("first", "second", "removed")])
        repo = Repository()
        batches = ScanBatches(repo, HourlyScanRunner(products, SimpleNamespace(execute=scan), max_concurrency=1))
        try:
            await batches.start(product_ids=["first"])
            next_batch = await batches.start(product_ids=["second", "removed"], enqueue_if_busy=True)
            self.assertEqual(next_batch.status, "queued")
            self.assertEqual([row.id for row in await repo.list_pending()], [next_batch.id])
            with self.assertRaises(ScanBatchRunningError):
                await batches.start(product_ids=["second"], enqueue_if_busy=True)
            await products.delete_many(["removed"])
            release.set()
            await asyncio.wait_for(done.wait(), 2)
            result, _ = await batches.get(next_batch.id)
            self.assertEqual((result.status, result.finished_count, result.technical_failure), ("finished", 2, 1))
            self.assertEqual(visited, ["first", "second"])
        finally:
            release.set()
            await batches.stop()

    async def test_result_is_visible_while_second_product_is_running(self):
        second_started = asyncio.Event()
        release = asyncio.Event()

        async def scan(product_id):
            if product_id == "second":
                second_started.set()
                await release.wait()
            return SimpleNamespace(
                observation=ScanObservation(ProductScanStatus.HEALTHY),
                scan=SimpleNamespace(id=f"scan-{product_id}"),
            )

        products = MemoryProductRepository([product("first"), product("second"), product("unsupported", "temu")])
        runner = HourlyScanRunner(products, SimpleNamespace(execute=scan), max_concurrency=1, live_only=True)
        batches = ScanBatches(MemoryScanBatchRepository(), runner)
        for invalid in (["missing"], ["unsupported"], ["first", "first"], []):
            with self.assertRaises(ValueError):
                await batches.start(product_ids=invalid)
        created = await batches.start(product_ids=["first", "second"])
        self.assertEqual(created.total, 2)
        try:
            await asyncio.wait_for(second_started.wait(), timeout=2)
            batch, items = await batches.get(created.id)
            self.assertEqual((batch.status, batch.finished_count, batch.healthy), ("running", 1, 1))
            self.assertEqual([item.scan_id for item in items], ["scan-first"])
            with self.assertRaises(ScanBatchRunningError):
                await batches.start()
        finally:
            release.set()
            await batches.stop()
        batch, items = await batches.get(created.id)
        self.assertEqual((batch.status, batch.finished_count, len(items)), ("finished", 2, 2))
        single = await batches.start(product_ids=["second"])
        await batches.stop()
        _, items = await batches.get(single.id)
        self.assertEqual([item.product_id for item in items], ["second"])

    async def test_sql_recovery_preserves_partial_items_and_counts(self):
        engine = create_sqlalchemy_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        sessions = create_session_factory(engine)
        repository = SqlAlchemyScanBatchRepository(sessions)
        now = datetime.now(timezone.utc)
        await repository.create(ScanBatch("batch", 2, now))
        item = ScanBatchItem("first", ProductScanStatus.TECHNICAL_FAILURE, now, "SCAN_TIMEOUT")
        await repository.record_product_result("batch", item)
        await repository.record_product_result("batch", item)
        recreated = SqlAlchemyScanBatchRepository(sessions)
        await ScanBatches(recreated, None).recover_interrupted()
        batch, items = await recreated.get("batch", item_limit=None)
        self.assertEqual((batch.status, batch.finished_count, batch.technical_failure), ("failed", 1, 1))
        self.assertEqual(batch.failed_product_ids, ["first"])
        self.assertEqual([(item.product_id, item.error_code) for item in items], [("first", "SCAN_TIMEOUT")])
        self.assertFalse(await recreated.has_running())
