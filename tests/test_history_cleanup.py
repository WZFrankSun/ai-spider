import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from app.monitoring.adapters.mysql.engine import create_session_factory, create_sqlalchemy_engine
from app.monitoring.adapters.mysql.history_repository import SqlAlchemyHistoryRepository
from app.monitoring.adapters.mysql.models import (
    AlertArchiveModel, AlertModel, AlertTransitionModel, ArtifactModel, Base,
    ScanBatchItemModel, ScanBatchModel, ScanRunModel,
)
from app.monitoring.application.history_cleanup import HistoryCleanup
from app.monitoring.application.scan_product import ScanCoordinator


class HistoryCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.cutoff = self.now - timedelta(days=7)
        self.engine = create_sqlalchemy_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(self.engine.dispose)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = create_session_factory(self.engine)
        self.repo = SqlAlchemyHistoryRepository(self.sessions)
        self.cleanup = HistoryCleanup(self.repo, self.root, ScanCoordinator())

    def scan(self, id, product, status, time):
        return ScanRunModel(id=id, product_id=product, status=status, started_at=time, finished_at=time)

    async def insert(self, *rows):
        async with self.sessions() as session, session.begin():
            session.add_all(rows)

    async def test_boundary_latest_reliable_running_batch_and_repeat(self):
        old = self.now - timedelta(days=30)
        await self.insert(
            self.scan("old", "p", "technical_failure", self.cutoff - timedelta(seconds=1)),
            self.scan("edge", "p", "technical_failure", self.cutoff),
            self.scan("recent", "p", "technical_failure", self.cutoff + timedelta(seconds=1)),
            self.scan("reliable", "p", "healthy", old),
            self.scan("running-ref", "p", "technical_failure", old),
            self.scan("idle-product", "other", "healthy", old),
            ScanBatchModel(id="expired", status="finished", total=1, started_at=old,
                           finished_at=self.cutoff, failed_product_ids=[]),
            ScanBatchModel(id="running", status="running", total=1, started_at=old, failed_product_ids=[]),
        )
        await self.insert(*[
            ScanBatchItemModel(batch_id=batch, product_id="p", status="technical_failure",
                               scan_id=scan, finished_at=old)
            for batch, scan in (("expired", "edge"), ("running", "running-ref"))
        ])
        preview = await self.cleanup.execute(now=self.now)
        self.assertEqual(preview.candidate_counts["scan_runs"], 2)
        self.assertEqual(sum(preview.deleted_counts.values()), 0)
        applied = await self.cleanup.execute(now=self.now, dry_run=False)
        self.assertEqual(applied.deleted_counts, preview.candidate_counts)
        async with self.sessions() as session:
            self.assertEqual(set(await session.scalars(select(ScanRunModel.id))),
                             {"recent", "reliable", "running-ref", "idle-product"})
            self.assertEqual(list(await session.scalars(select(ScanBatchModel.id))), ["running"])
        self.assertEqual(sum((await self.cleanup.execute(now=self.now, dry_run=False)).deleted_counts.values()), 0)

    async def test_repeat_archive_id_preserves_shared_transitions_until_last_instance_expires(self):
        old = self.cutoff - timedelta(days=1)
        data = dict(product_id="p", type="PRODUCT_ADD_TO_CART_MISSING", status="dismissed", created_at=old)
        await self.insert(
            AlertArchiveModel(alert_id="legacy", **data, metadata_json={}, updated_at=self.cutoff,
                              archived_at=self.now, archive_reason="test"),
            AlertArchiveModel(alert_id="legacy", **data, metadata_json={}, updated_at=self.now,
                              archived_at=self.now, archive_reason="test"),
            AlertModel(id="new", **dict(data, status="open"), updated_at=self.now, metadata_json={}),
            AlertTransitionModel(alert_id="legacy", from_status="open", to_status="dismissed", created_at=self.cutoff),
        )
        result = await self.cleanup.execute(now=self.now, dry_run=False)
        self.assertEqual(result.deleted_counts["alert_archives"], 1)
        self.assertEqual(result.deleted_counts["alert_transitions"], 0)
        result = await self.cleanup.execute(now=self.now + timedelta(days=7), dry_run=False)
        self.assertEqual(result.deleted_counts["alert_archives"], 1)
        self.assertEqual(result.deleted_counts["alert_transitions"], 1)
        self.assertEqual(result.deleted_counts["alerts"], 0)

    async def test_failure_rolls_back_batch_items_and_parent(self):
        await self.insert(ScanBatchModel(id="old", status="finished", total=1, started_at=self.cutoff,
                                         finished_at=self.cutoff, failed_product_ids=[]))
        await self.insert(ScanBatchItemModel(batch_id="old", product_id="p", status="healthy", finished_at=self.cutoff))
        original = self.repo._delete

        async def fail(session, model, column, keys):
            if model is ScanBatchModel:
                raise OperationalError("fixture", {}, Exception())
            return await original(session, model, column, keys)

        with patch.object(self.repo, "_delete", side_effect=fail), self.assertLogs(level="ERROR"):
            result = await self.cleanup.execute(now=self.now, dry_run=False)
        self.assertEqual(result.failed_count, 1)
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(ScanBatchItemModel)), 1)
            self.assertEqual(await session.scalar(select(func.count()).select_from(ScanBatchModel)), 1)

    async def test_deleted_artifact_index_requires_missing_file_and_no_retained_reference(self):
        scan = self.scan("latest", "p", "healthy", self.cutoff)
        scan.full_screenshot_path = "linked.png"
        (self.root / "present.png").write_bytes(b"fixture")
        artifacts = [ArtifactModel(id=path, path=path, product_id="p", country="DE", platform="amazon", sku="p",
                                   artifact_type="full", created_at=self.cutoff, deleted_at=self.cutoff)
                     for path in ("linked.png", "present.png", "unreferenced.png")]
        await self.insert(scan, *artifacts)
        result = await self.cleanup.execute(now=self.now, dry_run=False)
        self.assertEqual(result.deleted_counts["artifacts"], 1)
        async with self.sessions() as session:
            self.assertEqual(set(await session.scalars(select(ArtifactModel.id))), {"linked.png", "present.png"})
