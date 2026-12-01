import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from app.monitoring.adapters.artifact_store_local import LocalArtifactStore
from app.monitoring.adapters.memory_repositories import MemoryAlertRepository, MemoryArtifactRepository, MemoryScanRepository
from app.monitoring.api.routes import MonitoringContainer, create_monitoring_app
from app.monitoring.application.artifact_cleanup import ArtifactCleanup, run_artifact_cleanup_forever
from app.monitoring.domain.models import Alert, AlertStatus, AlertType, Scan, ScanObservation, ProductScanStatus
from test_artifact_retention import artifact


class ArtifactCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_cleanup_preserves_active_alerts_and_only_deletes_older_completed_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LocalArtifactStore(directory)
            repository = MemoryArtifactRepository()
            alerts = MemoryAlertRepository()
            now = datetime.now(timezone.utc)
            old = now - timedelta(days=4)
            records = [
                artifact("health-old.png", "healthy", old),
                artifact("health-current.png", "healthy", now),
                artifact("risk-kept.png", "inventory_risk", old),
                artifact("risk-expired.png", "technical_failure", old, product_id="other"),
            ]
            for record in records:
                (Path(directory) / record.path).write_bytes(b"fixture")
            await repository.add_many(records)
            await alerts.save(Alert("closed", AlertType.PRODUCT_ADD_TO_CART_MISSING, AlertStatus.RESOLVED, "product-1"))
            await alerts.save(Alert("open", AlertType.PRODUCT_ADD_TO_CART_MISSING, AlertStatus.OPEN, "product-1"))
            scans = MemoryScanRepository()
            for record in records:
                status = ProductScanStatus(record.scan_status)
                observation = ScanObservation(status, full_screenshot_path=record.path)
                await scans.add(Scan(record.artifact_id, record.product_id, status, observation,
                                     record.created_at, record.created_at))
            result = await ArtifactCleanup(repository, alerts, store, scans=scans).execute(now=now)

            self.assertEqual(set(result.deleted_ids), {"risk-expired.png"})
            self.assertEqual(result.scanned_count, 4)
            self.assertEqual({p.name for p in Path(directory).iterdir()}, {"health-old.png", "health-current.png", "risk-kept.png"})
            self.assertEqual({record.artifact_id for record in await repository.list_active()},
                             {"health-old.png", "health-current.png", "risk-kept.png"})

    async def test_scheduler_logs_failure_and_stops_after_next_cycle(self):
        stop = asyncio.Event()

        async def cycle():
            if execute.await_count == 1:
                raise RuntimeError("temporary failure")
            stop.set()

        execute = AsyncMock(side_effect=cycle)
        with self.assertLogs("app.monitoring.application.artifact_cleanup", level="ERROR"):
            await asyncio.wait_for(run_artifact_cleanup_forever(
                SimpleNamespace(execute=execute), interval_seconds=0.01, stop_event=stop
            ), timeout=2)
        self.assertEqual(execute.await_count, 2)


class ArtifactCleanupApiTests(unittest.TestCase):
    def test_only_indexed_expired_file_is_deleted_by_http_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LocalArtifactStore(directory)
            repository = MemoryArtifactRepository()
            container = MonitoringContainer.demo()
            container.artifact_cleanup = ArtifactCleanup(repository, container.alerts, store, scans=container.scans)
            old = datetime.now(timezone.utc) - timedelta(days=4)
            for name in ("indexed.png", "unindexed.png"):
                (Path(directory) / name).write_bytes(b"fixture")
            with TestClient(create_monitoring_app(container)) as client:
                client.portal.call(repository.add_many, [artifact("indexed.png", "technical_failure", old)])
                status = ProductScanStatus.TECHNICAL_FAILURE
                observation = ScanObservation(status, full_screenshot_path="indexed.png")
                client.portal.call(container.scans.add, Scan("s", "product-1", status, observation, old, old))
                result = client.post("/api/artifacts/cleanup")
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["data"], {"deleted_count": 1, "deleted_ids": ["indexed.png"], "scanned_count": 1})
            self.assertTrue((Path(directory) / "unindexed.png").exists())
