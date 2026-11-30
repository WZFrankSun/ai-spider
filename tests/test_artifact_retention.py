import unittest
from datetime import datetime, timedelta, timezone

from app.monitoring.adapters.artifact_store_local import LocalArtifactStore
from app.monitoring.application.artifact_retention import ArtifactRetentionService
from app.monitoring.application.ports import ArtifactRecord


def artifact(artifact_id, status, created_at):
    return ArtifactRecord(artifact_id, "product-1", "DE", "amazon", "SKU", "full",
                          artifact_id, created_at, scan_status=status)


class ArtifactRetentionTests(unittest.IsolatedAsyncioTestCase):
    async def test_health_artifact_is_deleted_after_next_health_scan(self):
        service = ArtifactRetentionService(LocalArtifactStore("output/test-retention"))
        record = artifact("health-1", "healthy", datetime.now(timezone.utc))

        deleted = await service.cleanup([record], completed_health_artifact_ids={"health-1"})

        self.assertEqual(deleted, ["health-1"])

    async def test_unprocessed_exception_is_retained_for_three_days(self):
        service = ArtifactRetentionService(LocalArtifactStore("output/test-retention"))
        record = artifact("error-1", "inventory_risk", datetime.now(timezone.utc) - timedelta(days=2, hours=23))

        deleted = await service.cleanup([record], now=datetime.now(timezone.utc))

        self.assertEqual(deleted, [])

    async def test_unprocessed_exception_is_deleted_after_three_days(self):
        service = ArtifactRetentionService(LocalArtifactStore("output/test-retention"))
        record = artifact("error-1", "technical_failure", datetime.now(timezone.utc) - timedelta(days=3, seconds=1))

        deleted = await service.cleanup([record], now=datetime.now(timezone.utc))

        self.assertEqual(deleted, ["error-1"])

    async def test_unclassified_evidence_is_retained(self):
        service = ArtifactRetentionService(LocalArtifactStore("output/test-retention"))
        record = artifact("error-1", "", datetime.now(timezone.utc) - timedelta(days=30))
        self.assertEqual(await service.cleanup([record]), [])


if __name__ == "__main__":
    unittest.main()
