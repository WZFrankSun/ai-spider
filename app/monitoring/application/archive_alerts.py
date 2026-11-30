from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.monitoring.application.ports import AlertRepository
from app.monitoring.domain.policies import is_archivable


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
