import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.monitoring.adapters.mysql.engine import create_session_factory, create_sqlalchemy_engine
from app.monitoring.adapters.mysql.models import AlertTransitionModel, Base
from app.monitoring.adapters.mysql.repositories import SqlAlchemyAlertRepository
from app.monitoring.api.routes import MonitoringContainer
from app.monitoring.application.dismiss_alert import DismissRequest
from app.monitoring.domain.models import AlertStatus, ProductScanStatus


class AlertTransitionTests(unittest.IsolatedAsyncioTestCase):
    async def test_scan_records_creation_and_reopen_only(self):
        container = MonitoringContainer.demo()
        first = await container.scan_product.execute("DE-001")
        await container.scan_product.execute("DE-001")
        alert = await container.alerts.get(first.alert.id)
        alert.status = AlertStatus.PENDING_VERIFICATION
        await container.alerts.save(alert)
        reopened = await container.scan_product.execute("DE-001")

        rows = container.alerts.transitions
        self.assertEqual([(r["from_status"], r["to_status"], r["scan_id"]) for r in rows], [
            (None, "open", first.scan.id), ("pending_verification", "reopened", reopened.scan.id),
        ])

    async def test_verify_records_only_changed_states(self):
        for outcome, final_status in (
            (ProductScanStatus.HEALTHY, "resolved"),
            (ProductScanStatus.INVENTORY_RISK, "reopened"),
            (ProductScanStatus.TECHNICAL_FAILURE, "pending_verification"),
        ):
            with self.subTest(outcome=outcome):
                container = MonitoringContainer.demo()
                result = await container.scan_product.execute("DE-001")
                container.scanner.set_outcome("DE-001", outcome)
                await container.verify_alert.execute(result.alert.id)
                transitions = container.alerts.transitions[1:]
                self.assertEqual(
                    (transitions[0]["from_status"], transitions[0]["to_status"],
                     transitions[0]["operator"], transitions[0]["scan_id"]),
                    ("open", "pending_verification", "local-operator", None),
                )
                if outcome == ProductScanStatus.TECHNICAL_FAILURE:
                    self.assertEqual(len(transitions), 1)
                    await container.verify_alert.execute(result.alert.id)
                    self.assertEqual(len(container.alerts.transitions), 2)
                else:
                    self.assertEqual(len(transitions), 2)
                    self.assertEqual((transitions[1]["from_status"], transitions[1]["to_status"],
                                      transitions[1]["operator"]), ("pending_verification", final_status, "system"))
                    latest = await container.scans.latest_for("DE-001")
                    self.assertEqual(transitions[1]["scan_id"], latest.id)

    async def test_dismiss_transition_is_idempotent(self):
        container = MonitoringContainer.demo()
        result = await container.scan_product.execute("DE-001")
        request = DismissRequest("operator", "false_positive", "checked")
        await container.dismiss_alert.execute(result.alert.id, request)
        await container.dismiss_alert.execute(result.alert.id, request)
        row, = container.alerts.transitions[1:]
        self.assertEqual((row["from_status"], row["to_status"], row["operator"], row["scan_id"]),
                         ("open", "dismissed", "operator", None))

    async def test_transition_failure_does_not_undo_scan_verify_or_dismiss(self):
        container = MonitoringContainer.demo()
        with patch.object(container.alerts, "record_transition", AsyncMock(side_effect=RuntimeError("write failed"))):
            with self.assertLogs("app.monitoring.application", level="ERROR") as logs:
                first = await container.scan_product.execute("DE-001")
                self.assertEqual(first.product.status, ProductScanStatus.INVENTORY_RISK)
                container.scanner.set_outcome("DE-001", ProductScanStatus.HEALTHY)
                await container.verify_alert.execute(first.alert.id)
                self.assertEqual((await container.alerts.get(first.alert.id)).status, AlertStatus.RESOLVED)
                container.scanner.set_outcome("DE-001", ProductScanStatus.INVENTORY_RISK)
                second = await container.scan_product.execute("DE-001")
                await container.dismiss_alert.execute(second.alert.id, DismissRequest("operator", "false_positive", ""))
                self.assertEqual((await container.alerts.get(second.alert.id)).status, AlertStatus.DISMISSED)
            self.assertEqual(len(logs.records), 5)

    async def test_sql_persists_status_history_with_scan_ids(self):
        engine = create_sqlalchemy_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        sessions = create_session_factory(engine)
        demo = MonitoringContainer.demo()
        repository = SqlAlchemyAlertRepository(sessions)
        container = MonitoringContainer.from_dependencies(demo.products, demo.scanner, alerts=repository)
        first = await container.scan_product.execute("DE-001")
        demo.scanner.set_outcome("DE-001", ProductScanStatus.HEALTHY)
        await container.verify_alert.execute(first.alert.id)
        latest = await container.scans.latest_for("DE-001")

        async with sessions() as session:
            rows = (await session.scalars(select(AlertTransitionModel).order_by(AlertTransitionModel.id))).all()
        self.assertEqual([(r.alert_id, r.from_status, r.to_status, r.scan_id) for r in rows], [
            (first.alert.id, None, "open", first.scan.id),
            (first.alert.id, "open", "pending_verification", None),
            (first.alert.id, "pending_verification", "resolved", latest.id),
        ])
