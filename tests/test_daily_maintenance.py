import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sqlalchemy import event

from app.monitoring.adapters.mysql.engine import create_sqlalchemy_engine
from app.monitoring.adapters.mysql.models import Base
from app.monitoring.application.daily_maintenance import DailyMaintenance, run_daily_maintenance
from app.monitoring.entrypoints.preview_maintenance import preview
from app.monitoring.entrypoints.service import start_monitoring_runtime, stop_monitoring_runtime
from app.monitoring.runtime_config import MonitoringRuntimeConfig, load_monitoring_config


class DailyMaintenanceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.marker = self.root / "last-success"
        self.now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.archive = AsyncMock()
        self.images = AsyncMock(return_value=SimpleNamespace(failed_count=0, diagnostics={}))
        self.history = AsyncMock(return_value=SimpleNamespace(failed_count=0))

    def maintenance(self):
        return DailyMaintenance(SimpleNamespace(execute=self.archive), SimpleNamespace(execute=self.images),
                                SimpleNamespace(execute=self.history), self.marker)

    async def test_daily_run_serializes_and_restart_reads_marker(self):
        maintenance = self.maintenance()
        results = await asyncio.gather(*[maintenance.run_if_due(now=self.now) for _ in range(3)])
        self.assertEqual(results, [True, False, False])
        self.history.assert_awaited_once_with(now=self.now, dry_run=False)
        restarted = self.maintenance()
        self.assertFalse(await restarted.run_if_due(now=self.now + timedelta(hours=23)))
        self.assertTrue(await restarted.run_if_due(now=self.now + timedelta(days=1)))

    async def test_loop_retries_failure_before_recording_success(self):
        self.images.side_effect = [OSError("test"), SimpleNamespace(failed_count=0, diagnostics={})]
        stop = asyncio.Event()

        async def finish(**kwargs):
            stop.set()
            return SimpleNamespace(failed_count=0)

        self.history.side_effect = finish
        with self.assertLogs(level="ERROR"):
            await asyncio.wait_for(run_daily_maintenance(self.maintenance(), stop, check_seconds=0.01), 2)
        self.assertEqual(self.images.await_count, 2)
        self.assertTrue(self.marker.is_file())

    async def test_startup_keeps_daily_disabled_by_default_and_stops_legacy_when_enabled(self):
        self.assertFalse(load_monitoring_config({}).daily_maintenance_enabled)
        maintenance = SimpleNamespace(run_if_due=AsyncMock())
        state = SimpleNamespace(daily_maintenance=maintenance, artifact_cleanup=object())
        settings = MonitoringRuntimeConfig(mode="real", daily_maintenance_enabled=True,
                                           archive_enabled=True, artifact_cleanup_enabled=True)
        handles = await start_monitoring_runtime(state, settings)
        try:
            await asyncio.sleep(0)
            maintenance.run_if_due.assert_awaited_once()
            self.assertIsNone(handles.archive_task)
            self.assertIsNone(handles.artifact_cleanup_task)
            self.assertIsNone(handles.scheduler_task)
            self.assertFalse(state.scheduler_running)
        finally:
            await stop_monitoring_runtime(handles)
        self.assertTrue(handles.daily_maintenance_task.done())

    async def test_preview_only_selects_and_does_not_create_evidence_directory(self):
        from unittest.mock import patch

        url = "sqlite+aiosqlite:///" + (self.root / "preview.db").as_posix()
        engine = create_sqlalchemy_engine(url)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        @event.listens_for(engine.sync_engine, "before_cursor_execute")
        def verify(connection, cursor, statement, params, context, executemany):
            self.assertTrue(statement.lstrip().upper().startswith("SELECT"), statement)

        artifacts = self.root / "missing"
        with patch("app.monitoring.entrypoints.preview_maintenance.create_sqlalchemy_engine", return_value=engine):
            report = await preview(MonitoringRuntimeConfig(database_url=url, artifact_root=artifacts))
        self.assertFalse(artifacts.exists())
        self.assertEqual(sum(report["history"]["candidate_counts"].values()), 0)
        self.assertEqual(report["images"]["deleted_count"], 0)
