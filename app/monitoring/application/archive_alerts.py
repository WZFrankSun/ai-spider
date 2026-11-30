import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.monitoring.application.ports import AlertRepository
from app.monitoring.domain.policies import is_archivable


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ArchiveResult:
    archived_count: int
    archived_ids: list[str]
    skipped_count: int
    reason: str = ""


class ArchiveAlerts:
    def __init__(self, alerts: AlertRepository, *, retention_hours: int = 12):
        if retention_hours < 1:
            raise ValueError("retention_hours must be at least 1")
        self.alerts = alerts
        self.retention_hours = retention_hours

    async def execute(self, *, now: datetime | None = None) -> ArchiveResult:
        current = now or datetime.now(timezone.utc)
        candidates = await self.alerts.list_archivable(
            before=current - timedelta(hours=self.retention_hours)
        )
        archived_ids = []
        for alert in candidates:
            if is_archivable(alert, now=current, retention_hours=self.retention_hours):
                # 仓储可能因并发更新跳过候选，逐条确认才能准确返回实际归档 ID。
                if await self.alerts.archive([alert], reason="retention_expired"):
                    archived_ids.append(alert.id)
        count = len(archived_ids)
        return ArchiveResult(count, archived_ids, len(candidates) - count)


async def run_archive_forever(
    archive_alerts: ArchiveAlerts, *, interval_seconds: float = 3600,
    stop_event: asyncio.Event | None = None,
) -> None:
    if interval_seconds <= 0:
        raise ValueError("interval_seconds must be positive")
    stop = stop_event if stop_event is not None else asyncio.Event()
    while not stop.is_set():
        try:
            await archive_alerts.execute()
        except Exception:
            logger.exception("alert archive cycle failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
        except TimeoutError:
            continue
