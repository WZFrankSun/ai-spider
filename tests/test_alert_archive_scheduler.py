import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.monitoring.api.routes import MonitoringContainer
from app.monitoring.application.archive_alerts import run_archive_forever
from app.monitoring.entrypoints.service import start_monitoring_runtime, stop_monitoring_runtime
from app.monitoring.runtime_config import MonitoringRuntimeConfig, load_monitoring_config


class AlertArchiveSchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_cycle_is_logged_and_later_cycle_can_stop(self):
        stop = asyncio.Event()
        async def execute_cycle():
            if execute.await_count == 1:
                raise RuntimeError("temporary failure")
            stop.set()

        execute = AsyncMock(side_effect=execute_cycle)
        with self.assertLogs("app.monitoring.application.archive_alerts", level="ERROR") as logs:
            await asyncio.wait_for(run_archive_forever(
                SimpleNamespace(execute=execute), interval_seconds=0.001, stop_event=stop,
            ), timeout=2)
        self.assertEqual(execute.await_count, 2)
        self.assertIn("temporary failure", logs.output[0])

    async def test_lifecycle_starts_archive_independently_and_stops_it(self):
        container = MonitoringContainer.demo()
        config = MonitoringRuntimeConfig(mode="real", archive_enabled=True)
        handles = await start_monitoring_runtime(container, config)
        try:
            self.assertIsNone(handles.scheduler_task)
            self.assertIsNotNone(handles.archive_task)
        finally:
            await stop_monitoring_runtime(handles)
        self.assertTrue(handles.archive_task.done())

    def test_archive_configuration_defaults_and_invalid_values(self):
        config = load_monitoring_config({})
        self.assertFalse(config.archive_enabled)
        self.assertEqual((config.archive_interval_seconds, config.alert_retention_hours), (3600, 12))
        for name in ("MONITORING_ARCHIVE_INTERVAL_SECONDS", "MONITORING_ALERT_RETENTION_HOURS"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                load_monitoring_config({name: "0"})
        config = load_monitoring_config({
            "MONITORING_ARCHIVE_ENABLED": "true",
            "MONITORING_ARCHIVE_INTERVAL_SECONDS": "10",
            "MONITORING_ALERT_RETENTION_HOURS": "24",
        })
        self.assertEqual((config.archive_enabled, config.archive_interval_seconds, config.alert_retention_hours),
                         (True, 10, 24))
