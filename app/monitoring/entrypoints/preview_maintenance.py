import argparse
import asyncio
import json
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy.engine import make_url

from app.monitoring.adapters.mysql.artifact_repository import SqlAlchemyArtifactRepository
from app.monitoring.adapters.mysql.engine import create_session_factory, create_sqlalchemy_engine
from app.monitoring.adapters.mysql.history_repository import SqlAlchemyHistoryRepository
from app.monitoring.adapters.mysql.repositories import SqlAlchemyAlertRepository, SqlAlchemyScanRepository
from app.monitoring.application.artifact_cleanup import ArtifactCleanup
from app.monitoring.application.delivery_diagnostics import DeliveryDiagnosticStore
from app.monitoring.application.history_cleanup import HistoryCleanup
from app.monitoring.domain.policies import is_archivable
from app.monitoring.runtime_config import load_monitoring_config


async def preview(config):
    database = make_url(config.database_url).database
    root = config.artifact_root.resolve()
    diagnostics = DeliveryDiagnosticStore(root.parent / "delivery-diagnostics")
    engine = create_sqlalchemy_engine(config.database_url)
    current = datetime.now(timezone.utc)
    try:
        sessions = create_session_factory(engine)
        alerts = SqlAlchemyAlertRepository(sessions)
        scans = SqlAlchemyScanRepository(sessions)
        indexed = SqlAlchemyArtifactRepository(sessions)
        # 预览无需启动服务或创建证据目录。
        images = ArtifactCleanup(indexed, alerts, SimpleNamespace(root=root), scans=scans,
                                 retention_days=config.artifact_retention_days, diagnostics=diagnostics)
        archive = await alerts.list_archivable(before=current - timedelta(hours=config.alert_retention_hours))
        history = HistoryCleanup(SqlAlchemyHistoryRepository(sessions), root, images.coordinator)
        image_report = await images.execute(now=current, dry_run=True)
        return {
            "database": database,
            "artifact_root": str(root),
            "diagnostic_root": str(diagnostics.root),
            "archive_candidates": sum(is_archivable(row, now=current, retention_hours=config.alert_retention_hours)
                                      for row in archive),
            "images": {**vars(image_report), "reasons": dict(image_report.reasons),
                       "diagnostics": dict(image_report.diagnostics)},
            "history": asdict(await history.execute(now=current, dry_run=True)),
        }
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description="只读预览每日维护范围")
    parser.add_argument("--dry-run", action="store_true", help="仅报告候选数据，默认启用")
    parser.parse_args()
    print(json.dumps(asyncio.run(preview(load_monitoring_config())), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
