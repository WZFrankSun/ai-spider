import logging

from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError

from app.monitoring.adapters.mysql.artifact_repository import _to_record
from app.monitoring.adapters.mysql.models import (
    AlertArchiveModel, AlertModel, AlertTransitionModel, ArtifactModel,
    ScanBatchItemModel, ScanBatchModel, ScanRunModel,
)
from app.monitoring.adapters.mysql.repositories import _to_alert, _to_archive, _to_scan
from app.monitoring.application.history_cleanup import HistoryReport, HistorySnapshot
from app.monitoring.domain.scan_batches import ScanBatch


logger = logging.getLogger(__name__)


class SqlAlchemyHistoryRepository:
    def __init__(self, sessions):
        self.sessions = sessions

    async def _snapshot(self, session, lock):
        async def rows(model):
            query = select(model).order_by(model.id).execution_options(populate_existing=True)
            if lock:
                query = query.with_for_update()
            return (await session.scalars(query)).all()

        # 归档也先锁主表，再访问归档表，保持锁顺序一致。
        alerts = [_to_alert(row) for row in await rows(AlertModel)]
        archives = [_to_archive(row) for row in await rows(AlertArchiveModel)]
        transitions = [{
            "id": row.id, "alert_id": row.alert_id, "from_status": row.from_status,
            "to_status": row.to_status, "scan_id": row.scan_id, "created_at": row.created_at,
        } for row in await rows(AlertTransitionModel)]
        batches = [ScanBatch(row.id, row.total, row.started_at, status=row.status, finished_at=row.finished_at)
                   for row in await rows(ScanBatchModel)]
        items = [(row.batch_id, row.product_id, row.scan_id) for row in await rows(ScanBatchItemModel)]
        scans = [_to_scan(row) for row in await rows(ScanRunModel)]
        artifacts = [_to_record(row) for row in await rows(ArtifactModel)]
        return HistorySnapshot(scans, alerts, archives, transitions, batches, items, artifacts)

    async def cleanup_history(self, planner, *, dry_run):
        report = HistoryReport({}, {}, {}, {})
        try:
            async with self.sessions() as session, session.begin():
                plan = planner(await self._snapshot(session, not dry_run))
                report = HistoryReport(plan.counts, dict.fromkeys(plan.ids, 0), plan.protected, plan.review)
                if dry_run:
                    return report
                removed = {}
                for model in (ScanBatchItemModel, ScanBatchModel, AlertTransitionModel, AlertArchiveModel, AlertModel):
                    name = model.__tablename__
                    keys = plan.ids["scan_batches"] if model is ScanBatchItemModel else plan.ids[name]
                    column = model.batch_id if model is ScanBatchItemModel else model.id
                    removed[name] = await self._delete(session, model, column, keys)
                # 批次关系删完后在同一事务重算，仍存在的引用须继续保护。
                refreshed = planner(await self._snapshot(session, True))
                for model in (ScanRunModel, ArtifactModel):
                    name = model.__tablename__
                    removed[name] = await self._delete(session, model, model.id, refreshed.ids[name] & plan.ids[name])
            report.deleted_counts = removed
        except SQLAlchemyError:
            logger.exception("history cleanup transaction failed")
            report.failed_count = 1
        return report

    @staticmethod
    async def _delete(session, model, column, keys):
        ordered = sorted(keys)
        count = 0
        for offset in range(0, len(ordered), 200):
            batch = ordered[offset:offset + 200]
            result = await session.execute(delete(model).where(column.in_(batch)))
            count += result.rowcount
        return count
