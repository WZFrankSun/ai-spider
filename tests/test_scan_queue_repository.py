import unittest
from datetime import datetime, timedelta, timezone

from app.monitoring.adapters.memory_repositories import MemoryScanBatchRepository
from app.monitoring.adapters.mysql.engine import create_session_factory, create_sqlalchemy_engine
from app.monitoring.adapters.mysql.models import Base
from app.monitoring.adapters.mysql.repositories import SqlAlchemyScanBatchRepository
from app.monitoring.domain.scan_batches import ScanBatch


class ScanQueueRepositoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_claim_preserves_queue_across_recovery_in_both_repositories(self):
        engine = create_sqlalchemy_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        for repo in (MemoryScanBatchRepository(), SqlAlchemyScanBatchRepository(create_session_factory(engine))):
            with self.subTest(repository=type(repo).__name__):
                now = datetime.now(timezone.utc)
                await repo.create(ScanBatch("legacy", 1, now))
                for id, queued_at in (("second", now + timedelta(microseconds=1)), ("first", now)):
                    await repo.create(ScanBatch(id, 1, now, status="queued", queued_at=queued_at,
                                                requested_product_ids=[id]))
                self.assertIsNone(await repo.claim_next(now))
                await repo.recover_interrupted(now, "interrupted")
                self.assertEqual([row.id for row in await repo.list_pending()], ["first", "second"])
                first = await repo.claim_next(now)
                self.assertEqual((first.id, first.status, first.requested_product_ids), ("first", "running", ["first"]))
                self.assertIsNone(await repo.claim_next(now))
                await repo.finish(first.id, now)
                self.assertEqual((await repo.claim_next(now)).id, "second")
                self.assertEqual((await repo.get("legacy", item_limit=0))[0].status, "failed")
