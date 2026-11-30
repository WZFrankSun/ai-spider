import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from app.monitoring.application.artifact_retention import ArtifactRetentionService
from app.monitoring.application.ports import AlertRepository, ArtifactRepository, ArtifactStore, ScanRepository
from app.monitoring.application.scan_product import ScanCoordinator, ScanInProgressError
from app.monitoring.domain.models import AlertStatus


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CleanupResult:
    deleted_count: int
    deleted_ids: list[str]
    scanned_count: int


class ArtifactCleanup:
    def __init__(
        self, artifacts: ArtifactRepository, alerts: AlertRepository, store: ArtifactStore,
        *, scans: ScanRepository, retention_days: int = 3, coordinator: ScanCoordinator | None = None,
    ):
        self.artifacts = artifacts
        self.alerts = alerts
        self.store = store
        self.scans = scans
        self.retention = ArtifactRetentionService(store, retention_days)
        self.coordinator = coordinator or ScanCoordinator()
        self._lock = asyncio.Lock()

    async def execute(self, *, now: datetime | None = None) -> CleanupResult:
        async with self._lock:
            current = now or datetime.now(timezone.utc)
            records = await self.artifacts.list_active()
            locked = set()
            try:
                # 巡检和复查会改变告警保护状态，清理时跳过正在处理的商品。
                for product_id in sorted({record.product_id for record in records}):
                    try:
                        self.coordinator.acquire(product_id)
                    except ScanInProgressError:
                        continue
                    locked.add(product_id)
                active_products = {
                    alert.product_id for alert in await self.alerts.list_all()
                    if alert.status not in (AlertStatus.RESOLVED, AlertStatus.DISMISSED)
                }
                completed = set()
                for product_id in sorted({
                    record.product_id for record in records
                    if record.scan_status == "healthy" and record.product_id in locked
                }):
                    latest = await self.scans.latest_for(product_id)
                    if latest is not None:
                        # 以已持久化的巡检轮次为准，避免提前移除同一轮的整页图或 ROI。
                        completed.update(record.artifact_id for record in await self.artifacts.list_healthy_before(
                            product_id, before=latest.started_at
                        ))
                deleted_ids = []
                for record in records:
                    if record.product_id not in locked:
                        continue
                    deleted = await self.retention.cleanup(
                        [record], now=current, completed_health_artifact_ids=completed,
                        active_product_ids=active_products,
                    )
                    if deleted:
                        # 每张图处理完立即记账，后续图片失败也不会丢掉已完成的删除记录。
                        await self.artifacts.mark_deleted(record.artifact_id, current)
                        deleted_ids.extend(deleted)
                return CleanupResult(len(deleted_ids), deleted_ids, len(records))
            finally:
                for product_id in locked:
                    self.coordinator.release(product_id)

    async def delete_one(self, artifact_id: str) -> bool:
        # 与自动清理共用同一把锁，避免两个删除请求重复更新审计时间。
        async with self._lock:
            record = await self.artifacts.get(artifact_id)
            if record is None or record.deleted_at is not None:
                return False
            await self.store.delete(record.path)
            await self.artifacts.mark_deleted(record.artifact_id, datetime.now(timezone.utc))
            return True


async def run_artifact_cleanup_forever(
    cleanup: ArtifactCleanup, *, interval_seconds: float = 3600, stop_event: asyncio.Event | None = None,
) -> None:
    if interval_seconds <= 0:
        raise ValueError("interval_seconds must be positive")
    stop = stop_event if stop_event is not None else asyncio.Event()
    while not stop.is_set():
        try:
            await cleanup.execute()
        except Exception:
            logger.exception("artifact cleanup cycle failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
        except TimeoutError:
            continue
