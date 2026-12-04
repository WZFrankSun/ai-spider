import asyncio
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from app.monitoring.application.evidence_links import utc


logger = logging.getLogger(__name__)


class DailyMaintenance:
    def __init__(self, archive, artifacts, history, marker: Path):
        self.archive = archive
        self.artifacts = artifacts
        self.history = history
        self.marker = marker
        self._lock = asyncio.Lock()

    async def run_if_due(self, *, now=None):
        async with self._lock:
            current = utc(now or datetime.now(timezone.utc))
            try:
                previous = datetime.fromisoformat(self.marker.read_text(encoding="ascii"))
            except FileNotFoundError:
                previous = None
            # 未到期只读时间标记即可返回，避免提前查询数据库或遍历证据文件。
            if previous is not None and current - utc(previous) < timedelta(days=1):
                return False
            await self.archive.execute(now=current)
            images = await self.artifacts.execute(now=current)
            if images.failed_count or images.diagnostics.get("failed_count"):
                raise RuntimeError("daily evidence cleanup needs retry")
            history = await self.history.execute(now=current, dry_run=False)
            if history.failed_count:
                raise RuntimeError("daily history cleanup needs retry")
            # 仅在全部步骤成功后更新标记；重启后仍可继续上次未完成的维护。
            pending = self.marker.with_name(f"{self.marker.name}.{uuid4().hex}")
            try:
                with pending.open("x", encoding="ascii") as output:
                    output.write(current.isoformat())
                pending.replace(self.marker)
            finally:
                pending.unlink(missing_ok=True)
            return True


async def run_daily_maintenance(maintenance, stop_event, *, check_seconds=3600):
    # 每小时检查到期时间，也给失败步骤一小时后重试的机会。
    while not stop_event.is_set():
        try:
            await maintenance.run_if_due()
        except Exception:
            logger.exception("daily monitoring maintenance cycle failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=check_seconds)
        except TimeoutError:
            continue
