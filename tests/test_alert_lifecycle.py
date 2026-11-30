import unittest

from app.monitoring.adapters.mysql.engine import create_session_factory, create_sqlalchemy_engine
from app.monitoring.adapters.mysql.models import Base
from app.monitoring.adapters.mysql.repositories import SqlAlchemyAlertRepository
from app.monitoring.api.routes import MonitoringContainer
from app.monitoring.domain.models import AlertStatus, ProductScanStatus, new_alert_id


class AlertLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_product_reuses_active_alert_and_creates_new_id_after_recovery(self):
        engine = create_sqlalchemy_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        repository = SqlAlchemyAlertRepository(create_session_factory(engine))
        demo = MonitoringContainer.demo()
        container = MonitoringContainer.from_dependencies(demo.products, demo.scanner, alerts=repository)

        first = (await container.scan_product.execute("DE-001")).alert
        repeated = (await container.scan_product.execute("DE-001")).alert
        self.assertEqual((repeated.id, repeated.failure_count), (first.id, 2))

        demo.scanner.set_outcome("DE-001", ProductScanStatus.HEALTHY)
        self.assertEqual((await container.verify_alert.execute(first.id)).status, AlertStatus.RESOLVED)
        demo.scanner.set_outcome("DE-001", ProductScanStatus.INVENTORY_RISK)
        second = (await container.scan_product.execute("DE-001")).alert
        self.assertNotEqual(second.id, first.id)
        self.assertEqual((second.status, second.failure_count), (AlertStatus.OPEN, 1))
        self.assertEqual({a.id: (a.status, a.failure_count) for a in await repository.list_all()}, {
            first.id: (AlertStatus.RESOLVED, 2), second.id: (AlertStatus.OPEN, 1),
        })

    def test_generated_ids_have_expected_format_and_sample_has_no_duplicates(self):
        ids = [new_alert_id() for _ in range(128)]
        for alert_id in ids:
            self.assertRegex(alert_id, r"^alert-[0-9a-f]{12}$")
        self.assertEqual(len(ids), len(set(ids)))
