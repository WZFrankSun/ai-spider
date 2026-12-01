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
