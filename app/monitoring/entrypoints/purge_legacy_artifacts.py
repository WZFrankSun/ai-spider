import argparse
import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select

from app.monitoring.adapters.mysql.artifact_repository import SqlAlchemyArtifactRepository
from app.monitoring.adapters.mysql.engine import create_session_factory, create_sqlalchemy_engine
from app.monitoring.adapters.mysql.models import ScanRunModel
from app.monitoring.application.evidence_links import evidence_path
from app.monitoring.runtime_config import load_monitoring_config


@dataclass(frozen=True)
class PurgeReport:
    file_count: int
    total_bytes: int
    executed: bool


def purge_legacy_artifacts(
    root: Path, *, retention_days: int = 3, execute: bool = False,
    indexed_paths: set[str] | None = None, now: datetime | None = None,
) -> PurgeReport:
    if retention_days < 1:
        raise ValueError("retention_days must be at least 1")
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("artifact root must be a directory")
    indexed = {evidence_path(root, path) for path in indexed_paths or set()}
    cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=retention_days)).timestamp()
    count = size = 0
    for candidate in root.rglob("*"):
        if candidate.suffix.lower() != ".png" or candidate.is_symlink():
            continue
        resolved = candidate.resolve()
        # 跳过链接和已索引文件，历史清理只覆盖证据目录内的普通 PNG。
        if resolved != candidate or not resolved.is_relative_to(root) or resolved in indexed or not resolved.is_file():
            continue
        file_info = resolved.stat()
        if file_info.st_mtime >= cutoff:
            continue
        if execute:
            resolved.unlink()
        count += 1
        size += file_info.st_size
    return PurgeReport(count, size, execute)


async def _indexed_paths(database_url: str) -> set[str]:
    if not database_url:
        raise ValueError("database URL is required to exclude indexed evidence")
    engine = create_sqlalchemy_engine(database_url)
    try:
        sessions = create_session_factory(engine)
        protected = await SqlAlchemyArtifactRepository(sessions).list_indexed_paths()
        async with sessions() as session:
            paths = await session.execute(select(ScanRunModel.full_screenshot_path, ScanRunModel.roi_screenshot_path))
            protected.update(path for row in paths for path in row if path)
        return protected
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="按保留期清理未入索引的历史 PNG")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="仅报告预计删除的文件和字节数（默认）")
    mode.add_argument("--execute", action="store_true", help="实际删除报告范围内的文件")
    args = parser.parse_args()
    config = load_monitoring_config()
    report = purge_legacy_artifacts(
        config.artifact_root, retention_days=config.artifact_retention_days, execute=args.execute,
        indexed_paths=asyncio.run(_indexed_paths(config.database_url)),
    )
    action = "已删除" if report.executed else "预计删除（dry-run）"
    print(f"{action} {report.file_count} 个文件，{report.total_bytes} 字节")


if __name__ == "__main__":
    main()
