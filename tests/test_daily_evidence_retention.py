import io
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from PIL import Image

from app.monitoring.adapters.artifact_store_local import LocalArtifactStore
from app.monitoring.adapters.memory_repositories import MemoryAlertRepository, MemoryArtifactRepository, MemoryScanRepository
from app.monitoring.application.artifact_cleanup import ArtifactCleanup
from app.monitoring.domain.models import Alert, AlertStatus, AlertType, ProductScanStatus, Scan, ScanObservation
from test_artifact_retention import artifact


class DailyEvidenceRetentionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        png = io.BytesIO()
        Image.new("RGB", (1, 1)).save(png, "PNG")
        self.png = png.getvalue()
        self.store = LocalArtifactStore(self.root)
        self.records = MemoryArtifactRepository()
        self.scans = MemoryScanRepository()
        self.alerts = MemoryAlertRepository()
        self.cleanup = ArtifactCleanup(self.records, self.alerts, self.store, scans=self.scans)

    async def scan(self, name, status, age, kinds=("full", "roi"), product="p"):
        at = self.now - age
        status = ProductScanStatus(status)
        obs = ScanObservation(status)
        for kind in kinds:
            filename = f"{name}-{kind}.png"
            (self.root / filename).write_bytes(self.png)
            setattr(obs, f"{kind}_screenshot_path", str(self.root / filename))
            row = artifact(filename, status.value, at, product_id=product)
            await self.records.add_many([replace(row, artifact_type=kind)])
        await self.scans.add(Scan(name, product, status, obs, at, at))

    async def test_thirty_risks_keep_complete_endpoints_and_recovery_until_day_seven(self):
        for i in range(30):
            await self.scan(str(i), "inventory_risk", timedelta(days=38-i))
        await self.scan("recovery", "healthy", timedelta(days=7))
        await self.scan("current", "healthy", timedelta(hours=1))
        alert = Alert("a", AlertType.PRODUCT_ADD_TO_CART_MISSING, AlertStatus.RESOLVED, "p",
                      metadata={"first_risk_scan_id":"0", "latest_risk_scan_id":"29", "recovery_scan_id":"recovery",
                                "closed_at":self.now.isoformat()})
        await self.alerts.save(alert)
        await self.alerts.archive([alert], reason="retention")
        preview = await self.cleanup.execute(now=self.now, dry_run=True)
        self.assertEqual((preview.candidate_count, preview.candidate_bytes, preview.deleted_count), (56, len(self.png) * 56, 0))
        result = await self.cleanup.execute(now=self.now + timedelta(days=7, seconds=-1))
        self.assertEqual(result.deleted_count, 56)
        self.assertTrue((self.root / "recovery-full.png").exists())
        self.assertEqual((await self.cleanup.execute(now=self.now + timedelta(days=7))).deleted_count, 6)

    async def test_incomplete_replacement_and_busy_product_keep_old_health(self):
        await self.scan("h", "healthy", timedelta(days=5))
        await self.scan("new", "healthy", timedelta(days=1))
        (self.root / "new-roi.png").unlink()
        self.assertEqual((await self.cleanup.execute(now=self.now)).deleted_ids, [])
        (self.root / "new-roi.png").write_bytes(self.png[:20])
        self.assertEqual((await self.cleanup.execute(now=self.now)).deleted_ids, [])
        (self.root / "new-roi.png").write_bytes(self.png)
        self.cleanup.coordinator.acquire("p")
        try:
            self.assertEqual((await self.cleanup.execute(now=self.now)).deleted_ids, [])
        finally:
            self.cleanup.coordinator.release("p")
        self.assertEqual((await self.cleanup.execute(now=self.now)).deleted_count, 2)

    async def test_failure_retention_uses_capture_time_and_retries_file_failures(self):
        await self.scan("older", "technical_failure", timedelta(hours=74), ("full",))
        await self.scan("latest", "technical_failure", timedelta(hours=72), ("full",))
        await self.scan("empty", "technical_failure", timedelta(hours=1), ())
        early = await self.cleanup.execute(now=self.now - timedelta(seconds=1))
        self.assertEqual(early.deleted_ids, ["older-full.png"])
        with patch.object(self.store, "delete", AsyncMock(side_effect=PermissionError())):
            self.assertEqual((await self.cleanup.execute(now=self.now)).failed_count, 1)
        (self.root / "latest-full.png").unlink()
        self.assertEqual((await self.cleanup.execute(now=self.now)).deleted_ids, ["latest-full.png"])

    async def test_unlinked_risk_unsafe_path_and_other_product_are_reported(self):
        await self.scan("orphan", "inventory_risk", timedelta(days=30))
        await self.records.add_many([artifact("../outside", "technical_failure", self.now)])
        await self.scan("health", "healthy", timedelta(days=2), product="other")
        result = await self.cleanup.execute(now=self.now)
        self.assertEqual(result.deleted_ids, [])
        self.assertEqual(result.review_count, 3)

    async def test_unavailable_latest_risk_keeps_previous_complete_group(self):
        for i in range(3):
            await self.scan(str(i), "inventory_risk", timedelta(days=3-i))
        alert = Alert("a", AlertType.PRODUCT_ADD_TO_CART_MISSING, AlertStatus.OPEN, "p",
                      metadata={"first_risk_scan_id": "0", "latest_risk_scan_id": "2"})
        await self.alerts.save(alert)
        (self.root / "2-full.png").write_bytes(self.png[:30])
        self.assertEqual((await self.cleanup.execute(now=self.now)).deleted_count, 0)
        (self.root / "2-full.png").write_bytes(self.png)
        self.assertEqual(set((await self.cleanup.execute(now=self.now)).deleted_ids), {"1-full.png", "1-roi.png"})

    async def test_duplicate_legacy_alert_ids_do_not_share_transitions(self):
        await self.scan("first", "inventory_risk", timedelta(days=3))
        await self.scan("second", "inventory_risk", timedelta(days=1))
        legacy = Alert("old-id", AlertType.PRODUCT_ADD_TO_CART_MISSING, AlertStatus.DISMISSED, "p",
                       metadata={"closed_at": self.now.isoformat()})
        await self.alerts.save(legacy)
        await self.alerts.archive([legacy], reason="retention")
        legacy.status = AlertStatus.OPEN
        legacy.metadata.clear()
        await self.alerts.save(legacy)
        await self.alerts.record_transition(legacy, from_status=None, reason="risk", operator="", scan_id="first")
        result = await self.cleanup.execute(now=self.now)
        self.assertEqual((result.review_count, result.deleted_count), (4, 0))

    async def test_latest_failure_can_replace_healthy_even_with_active_stock_alert(self):
        await self.scan("h", "healthy", timedelta(days=3))
        await self.scan("risk", "inventory_risk", timedelta(days=2))
        await self.scan("f1", "technical_failure", timedelta(hours=12), ("full",))
        await self.scan("f2", "technical_failure", timedelta(hours=1), ("full",))
        alert = Alert("a", AlertType.PRODUCT_ADD_TO_CART_MISSING, AlertStatus.OPEN, "p",
                      metadata={"first_risk_scan_id": "risk", "latest_risk_scan_id": "risk"})
        await self.alerts.save(alert)
        result = await self.cleanup.execute(now=self.now)
        self.assertEqual(set(result.deleted_ids), {"h-full.png", "h-roi.png", "f1-full.png"})
        self.assertEqual(len(await self.records.list_active()), 3)
