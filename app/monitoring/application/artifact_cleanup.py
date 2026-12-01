import asyncio
import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.monitoring.application.artifact_retention import plan_retention
from app.monitoring.application.evidence_links import evidence_path, match_scan_evidence
from app.monitoring.application.ports import AlertRepository, ArtifactRepository, ArtifactStore, ScanRepository
from app.monitoring.application.scan_product import ScanCoordinator, ScanInProgressError


logger = logging.getLogger(__name__)


@dataclass
class CleanupResult:
    scanned_count: int
    deleted_count: int = 0
    deleted_ids: list[str] = field(default_factory=list)
    candidate_count: int = 0
    candidate_bytes: int = 0
    protected_count: int = 0
    review_count: int = 0
    failed_count: int = 0
    reasons: dict[str, int] = field(default_factory=Counter)
    diagnostics: dict[str, int] = field(default_factory=Counter)


class ArtifactCleanup:
    def __init__(
        self, artifacts: ArtifactRepository, alerts: AlertRepository, store: ArtifactStore,
        *, scans: ScanRepository, retention_days: int = 3, coordinator: ScanCoordinator | None = None,
        diagnostics=None,
    ):
        if retention_days < 1:
            raise ValueError("retention_days must be at least 1")
        self.artifacts = artifacts
        self.alerts = alerts
        self.store = store
        self.scans = scans
        self.retention_days = retention_days
        self.diagnostics = diagnostics
        self.coordinator = coordinator or ScanCoordinator()
        self._lock = asyncio.Lock()

    async def execute(self, *, now: datetime | None = None, dry_run: bool = False) -> CleanupResult:
        async with self._lock:
            current = now or datetime.now(timezone.utc)
            product_ids = {row.product_id for row in await self.artifacts.list_active()}
            diagnostic_ids = self.diagnostics.product_ids() if self.diagnostics else set()
            locked = set()
            try:
                for product_id in sorted(product_ids | diagnostic_ids):
                    try:
                        self.coordinator.acquire(product_id)
                    except ScanInProgressError:
                        continue
                    locked.add(product_id)
                records = await self.artifacts.list_all()
                alerts = await self.alerts.list_all()
                alerts.extend(await self.alerts.list_archived(limit=None))
                decisions = plan_retention(
                    self.store.root, records, await self.scans.list_all(), alerts,
                    await self.alerts.evidence_transitions(), locked, current, self.retention_days,
                )
                result = CleanupResult(len(decisions))
                for key, decision in decisions.items():
                    result.reasons.update(decision.reasons)
                    if decision.action == "review":
                        result.review_count += 1
                    elif decision.action == "protect":
                        result.protected_count += 1
                    else:
                        result.candidate_count += 1
                        result.candidate_bytes += decision.size
                        if dry_run:
                            continue
                        try:
                            await self.store.delete(decision.relative_path)
                            await self.artifacts.mark_deleted(key, current)
                        except Exception:
                            logger.exception("artifact cleanup failed for %s", key)
                            result.failed_count += 1
                        else:
                            result.deleted_ids.append(key)
                            result.deleted_count += 1
                if self.diagnostics:
                    result.diagnostics["review_count"] += self.diagnostics.unowned_count()
                    for product in diagnostic_ids & locked:
                        stats = self.diagnostics.cleanup(product, now=current, dry_run=dry_run)
                        for name in ("candidate_count", "candidate_bytes", "deleted_count", "protected_count",
                                     "review_count", "failed_count"):
                            result.diagnostics[name] += getattr(stats, name)
                    result.diagnostics["busy_product_count"] += len(diagnostic_ids - locked)
                return result
            finally:
                for product in locked:
                    self.coordinator.release(product)

    async def delete_one(self, artifact_id: str) -> bool:
        async with self._lock:
            record = await self.artifacts.get(artifact_id)
            if record is None or record.deleted_at is not None:
                return False
            path = evidence_path(self.store.root, record.path)
            if path is None:
                raise ValueError("invalid artifact path")
            try:
                self.coordinator.acquire(record.product_id)
            except ScanInProgressError:
                return False
            try:
                # 共用路径可能仍是另一轮扫描的证据，不能按单条索引删文件。
                links = match_scan_evidence(self.store.root, await self.scans.list_all(),
                                            await self.artifacts.list_all())
                if record.artifact_id not in links:
                    return False
                await self.store.delete(path.relative_to(self.store.root).as_posix())
                await self.artifacts.mark_deleted(record.artifact_id, datetime.now(timezone.utc))
                return True
            finally:
                self.coordinator.release(record.product_id)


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
