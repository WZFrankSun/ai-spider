import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from app.monitoring.api.routes import MonitoringContainer
from app.monitoring.application.dismiss_alert import DismissRequest
from app.monitoring.application.evidence_links import alert_evidence, match_scan_evidence
from app.monitoring.domain.models import ProductScanStatus


class AlertEvidenceTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_product_and_final_path(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            observation = SimpleNamespace(full_screenshot_path=str(root / "final.png"), roi_screenshot_path=None)
            scan = SimpleNamespace(id="s1", product_id="p", observation=observation)
            def record(name, product_id):
                return SimpleNamespace(artifact_id=name, path=name, product_id=product_id, artifact_type="full")
            records = [record("final.png", "p"), record("retry.png", "p")]
            self.assertEqual(match_scan_evidence(root, [scan], records), {"final.png": "s1"})
            scan.product_id = "other"
            self.assertEqual(match_scan_evidence(root, [scan], records), {})

    async def test_old_alert_requires_its_own_creation_transition(self):
        state = MonitoringContainer.demo()
        result = await state.scan_product.execute("DE-001")
        result.alert.metadata.clear()
        scans = {result.scan.id: result.scan}
        self.assertEqual(alert_evidence(result.alert, [], scans), {})
        transitions = await state.alerts.evidence_transitions()
        self.assertEqual(alert_evidence(result.alert, transitions, scans)["first_risk_scan_id"], result.scan.id)
        transitions[0]["alert_id"] = "another"
        self.assertEqual(alert_evidence(result.alert, transitions, scans), {})

    async def test_daily_risk_and_recheck(self):
        state = MonitoringContainer.demo()
        runs = [await state.scan_product.execute("DE-001") for _ in range(3)]
        alert = runs[-1].alert
        self.assertEqual(len({run.alert.id for run in runs}), 1)
        self.assertEqual(alert.metadata["first_risk_scan_id"], runs[0].scan.id)
        self.assertEqual(alert.metadata["latest_risk_scan_id"], runs[2].scan.id)
        alert = await state.verify_alert.execute(alert.id)
        latest = await state.scans.latest_for("DE-001")
        self.assertEqual(alert.metadata["latest_risk_scan_id"], latest.id)
        state.scanner.set_outcome("DE-001", ProductScanStatus.TECHNICAL_FAILURE)
        alert = await state.verify_alert.execute(alert.id)
        self.assertNotIn("closed_at", alert.metadata)
        state.scanner.set_outcome("DE-001", ProductScanStatus.HEALTHY)
        closed = await state.verify_alert.execute(alert.id)
        latest = await state.scans.latest_for("DE-001")
        self.assertEqual(closed.metadata["recovery_scan_id"], latest.id)
        self.assertIn("closed_at", closed.metadata)
        state.scanner.set_outcome("DE-001", ProductScanStatus.INVENTORY_RISK)
        again = await state.scan_product.execute("DE-001")
        self.assertNotEqual(again.alert.id, alert.id)
        ignored = await state.dismiss_alert.execute(again.alert.id, DismissRequest("operator", "ignored", ""))
        self.assertIn("closed_at", ignored.metadata)
        self.assertNotIn("recovery_scan_id", ignored.metadata)
