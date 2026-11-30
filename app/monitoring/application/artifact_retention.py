from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Iterable

from app.monitoring.application.ports import ArtifactRecord, ArtifactStore


class ArtifactRetentionService:
    def __init__(self, store: ArtifactStore, retention_days: int = 3):
        if retention_days < 1:
            raise ValueError("retention_days must be at least 1")
        self.store = store
        self.retention_days = retention_days

    async def cleanup(
        self,
        records: Iterable[ArtifactRecord],
        *,
        now: datetime | None = None,
        completed_health_artifact_ids: set[str] | None = None,
        active_product_ids: set[str] | None = None,
    ) -> list[str]:
        current_time = now or datetime.now(timezone.utc)
        if current_time.tzinfo is None:
            current_time = current_time.replace(tzinfo=timezone.utc)
        health_ids = completed_health_artifact_ids or set()
        deleted: list[str] = []
        for record in records:
            if self._should_delete(
                record,
                current_time,
                health_ids,
                active_product_ids or set(),
            ):
                await self.store.delete(record.path)
                deleted.append(record.artifact_id)
        return deleted

    def _should_delete(
        self,
        record: ArtifactRecord,
        now: datetime,
        completed_health_ids: set[str],
        active_product_ids: set[str],
    ) -> bool:
        if record.deleted_at is not None:
            return False
        if record.scan_status == "healthy":
            return record.artifact_id in completed_health_ids
        if record.scan_status not in ("inventory_risk", "technical_failure"):
            return False
        if record.product_id in active_product_ids:
            return False
        created_at = record.created_at
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        return created_at <= now - timedelta(days=self.retention_days)
