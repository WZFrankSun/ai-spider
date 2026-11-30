import unittest
from datetime import timedelta

from app.monitoring.adapters.memory_repositories import MemoryAlertRepository
from app.monitoring.adapters.mysql.engine import create_session_factory, create_sqlalchemy_engine
from app.monitoring.adapters.mysql.models import Base
from app.monitoring.adapters.mysql.repositories import SqlAlchemyAlertRepository
from app.monitoring.domain.models import Alert, AlertStatus, AlertType


class AlertRepositoryProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_memory_and_sql_agree_on_archive_and_active_status(self):
        engine = create_sqlalchemy_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        for repository in (MemoryAlertRepository(), SqlAlchemyAlertRepository(create_session_factory(engine))):
            with self.subTest(repository=type(repository).__name__):
                for status in AlertStatus:
                    alert = Alert(status.value, AlertType.PRODUCT_ADD_TO_CART_MISSING, status, status.value)
                    await repository.save(alert)
                    active = await repository.find_active_inventory_alert(alert.product_id)
                    self.assertEqual(active is None, status in (AlertStatus.RESOLVED, AlertStatus.DISMISSED))
                    self.assertEqual((await repository.get(alert.id)).updated_at, alert.updated_at)

                stale = await repository.get("resolved")
                self.assertNotIn(stale.id, {a.id for a in await repository.list_archivable(before=stale.updated_at)})
                eligible = await repository.list_archivable(before=stale.updated_at + timedelta(hours=1))
                self.assertEqual({a.id for a in eligible}, {"resolved", "dismissed"})
                reopened = await repository.get(stale.id)
                reopened.status = AlertStatus.REOPENED
                await repository.save(reopened)
                self.assertEqual(reopened.created_at, stale.created_at)
                self.assertEqual(await repository.archive(eligible, reason="manual"), 1)
                self.assertIsNotNone(await repository.get(stale.id))
                self.assertEqual(await repository.archive(eligible, reason="manual"), 0)
                self.assertEqual([a.alert_id for a in await repository.list_archived(limit=1)], ["dismissed"])
                self.assertEqual(await repository.delete(["missing", "open", "open"]), 1)
                self.assertIsNone(await repository.get("open"))
                self.assertEqual(await repository.delete([]), 0)
