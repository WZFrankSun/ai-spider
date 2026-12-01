import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock

from PIL import Image

from app.monitoring.adapters.artifact_store_local import LocalArtifactStore
from app.monitoring.adapters.memory_repositories import MemoryArtifactRepository
from app.monitoring.api.routes import MonitoringContainer
from app.monitoring.application.artifact_cleanup import ArtifactCleanup
from app.monitoring.application.artifact_indexing import ScanEvidence
from app.monitoring.domain.models import AlertStatus, ProductScanStatus, ScanObservation


class DailyMonitoringWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def test_daily_fault_and_verified_recovery_preserve_the_right_evidence(self):
        state = MonitoringContainer.demo()
        state.scan_product.retry_attempts = 1
        product = await state.products.get("DE-001")
        records = MemoryArtifactRepository()
        image = BytesIO()
        Image.new("RGB", (4, 4)).save(image, format="PNG")
        start = datetime.now(timezone.utc) - timedelta(days=6)
        with tempfile.TemporaryDirectory() as directory:
            store = LocalArtifactStore(directory)
            cleanup = ArtifactCleanup(records, state.alerts, store, scans=state.scans,
                                      coordinator=state.scan_product.coordinator)

            async def visit(day, status, *, verify=None):
                timestamp = start + timedelta(days=day)
                observation = ScanObservation(status, finished_at=timestamp)
                evidence = ScanEvidence(product, store)
                observation.full_screenshot_path = await evidence.save(image.getvalue(), timestamp, "full")
                if status != ProductScanStatus.TECHNICAL_FAILURE:
                    observation.roi_screenshot_path = await evidence.save(image.getvalue(), timestamp, "roi")
                await evidence.index(records, status)
                if status == ProductScanStatus.HEALTHY:
                    observation.matched_phrase = "In den Einkaufswagen"
                state.scanner.scan = AsyncMock(return_value=observation)
                if verify is None:
                    await state.scan_product.execute(product.id)
                else:
                    await state.verify_alert.execute(verify)
                return Path(observation.full_screenshot_path)

            risk = ProductScanStatus.INVENTORY_RISK
            pictures = [await visit(day, risk) for day in range(5)]
            alerts = await state.alerts.list_all()
            self.assertEqual(len(alerts), 1)
            fault = await visit(5, ProductScanStatus.TECHNICAL_FAILURE)
            await cleanup.execute(now=start + timedelta(days=5))
            self.assertEqual([path.exists() for path in pictures], [True, False, False, False, True])
            self.assertTrue(fault.exists())
            self.assertEqual((await state.alerts.get(alerts[0].id)).status, AlertStatus.OPEN)
            recovery = await visit(6, ProductScanStatus.HEALTHY, verify=alerts[0].id)
            self.assertEqual((await state.alerts.get(alerts[0].id)).status, AlertStatus.RESOLVED)
            await cleanup.execute(now=start + timedelta(days=13, seconds=-1))
            self.assertTrue(recovery.exists() and pictures[0].exists() and pictures[-1].exists())
            self.assertFalse(fault.exists())
            await cleanup.execute(now=start + timedelta(days=13))
            self.assertTrue(recovery.exists())
            self.assertFalse(pictures[0].exists() or pictures[-1].exists())
