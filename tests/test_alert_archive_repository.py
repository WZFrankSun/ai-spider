import unittest
from datetime import timezone

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.monitoring.adapters.mysql.engine import create_session_factory, create_sqlalchemy_engine
from app.monitoring.adapters.mysql.models import Base
from app.monitoring.adapters.mysql.repositories import SqlAlchemyAlertRepository
from app.monitoring.domain.models import Alert, AlertStatus, AlertType


class AlertArchiveRepositoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_sqlalchemy_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(self.engine.dispose)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.alerts = SqlAlchemyAlertRepository(create_session_factory(self.engine))

    async def save_resolved(self, count):
        alert = Alert("alert-item", AlertType.PRODUCT_ADD_TO_CART_MISSING, AlertStatus.RESOLVED,
                      "item", count, "verified", {"nested": {"count": count}})
        await self.alerts.save(alert)
        return alert

    async def test_reused_alert_id_archives_as_independent_complete_snapshots(self):
        first = await self.save_resolved(2)
        await self.alerts.record_transition(first, from_status="open", reason="verified", operator="test")
        self.assertEqual(await self.alerts.archive([first, first], reason="manual"), 1)
        self.assertIsNone(await self.alerts.get(first.id))
        second = await self.save_resolved(5)
        self.assertEqual(await self.alerts.archive([second], reason="retention_expired"), 1)

        snapshots = await self.alerts.list_archived()
        self.assertEqual(len(snapshots), 2)
        self.assertNotEqual(snapshots[0].id, snapshots[1].id)
        for snapshot, source, reason in zip(snapshots, (second, first), ("retention_expired", "manual")):
            for field in ("product_id", "type", "status", "failure_count", "operator_note",
                          "metadata", "created_at", "updated_at"):
                self.assertEqual(getattr(snapshot, field), getattr(source, field))
            self.assertEqual(snapshot.alert_id, source.id)
            self.assertEqual(snapshot.archive_reason, reason)
            self.assertEqual(snapshot.archived_at.tzinfo, timezone.utc)
        async with self.engine.connect() as connection:
            self.assertEqual((await connection.execute(text("SELECT COUNT(*) FROM alert_transitions"))).scalar_one(), 1)

    async def test_delete_failure_rolls_back_inserted_snapshot(self):
        alert = await self.save_resolved(2)
        async with self.engine.begin() as connection:
            await connection.execute(text(
                "CREATE TRIGGER block_alert_delete BEFORE DELETE ON alerts "
                "BEGIN SELECT RAISE(ABORT, 'forced delete failure'); END"
            ))

        with self.assertRaises(IntegrityError):
            await self.alerts.archive([alert], reason="manual")

        self.assertIsNotNone(await self.alerts.get(alert.id))
        self.assertEqual(await self.alerts.list_archived(), [])
