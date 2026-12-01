from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import AsyncIterator

from app.monitoring.application.archive_alerts import ArchiveAlerts, run_archive_forever
from app.monitoring.application.artifact_cleanup import run_artifact_cleanup_forever
from app.monitoring.application.daily_maintenance import run_daily_maintenance
from app.monitoring.application.scheduled_scan import HourlyScanRunner
from app.monitoring.application.scan_batches import ScanBatches
from app.monitoring.adapters.mysql.health import check_database
from app.monitoring.entrypoints.hourly_scan import run_forever
from app.monitoring.runtime_config import MonitoringRuntimeConfig


@dataclass
class RuntimeHandles:
    stop_event: asyncio.Event
    scheduler_task: asyncio.Task | None
    browser_manager: object | None
    scheduler_enabled: bool
    archive_task: asyncio.Task | None = None
    artifact_cleanup_task: asyncio.Task | None = None
    scan_batches: ScanBatches | None = None
    daily_maintenance_task: asyncio.Task | None = None


async def start_monitoring_runtime(
    container,
    config: MonitoringRuntimeConfig,
    *,
    runner: object | None = None,
) -> RuntimeHandles:
    batches = getattr(container, "scan_batches", None)
    if batches is not None:
        await batches.recover_interrupted()
    if config.mode != "real":
        if batches is not None:
            await batches.resume_pending()
        return RuntimeHandles(asyncio.Event(), None, None, False, scan_batches=batches)

    maintenance = getattr(container, "daily_maintenance", None)
    if config.daily_maintenance_enabled and maintenance is None:
        raise RuntimeError("daily maintenance requires persistent storage")

    database_engine = getattr(container, "database_engine", None)
    if database_engine is not None:
        health = await check_database(database_engine)
        if not health.ok:
            raise RuntimeError(health.error or "database health check failed")

    scanner = getattr(container, "scanner", None)
    catalog_products = getattr(container, "catalog_products", None)
    if catalog_products:
        for product in catalog_products:
            await container.products.seed(product)
    browser_manager = getattr(scanner, "browser_manager", None)
    if browser_manager is not None:
        await browser_manager.start()
    if batches is not None:
        await batches.resume_pending()

    stop_event = asyncio.Event()
    scheduler_task = None
    enabled = bool(config.scheduler_enabled)
    if enabled:
        scan_runner = runner or (batches.runner if batches is not None else HourlyScanRunner(
            container.products,
            container.scan_product,
            live_only=getattr(container, "mode", "real") == "real",
            max_concurrency=config.max_concurrency,
            per_product_timeout_seconds=config.scan_timeout_seconds,
        ))
        scheduler_task = asyncio.create_task(
            run_forever(
                scan_runner,
                interval_seconds=config.scan_interval_seconds,
                stop_event=stop_event,
            )
        )
    container.scheduler_enabled = enabled
    container.scheduler_running = bool(scheduler_task)
    archive_task = None
    if config.archive_enabled and not config.daily_maintenance_enabled:
        archive_task = asyncio.create_task(run_archive_forever(
            ArchiveAlerts(container.alerts, retention_hours=config.alert_retention_hours),
            interval_seconds=config.archive_interval_seconds,
            stop_event=stop_event,
        ))
    cleanup_task = None
    cleanup = getattr(container, "artifact_cleanup", None)
    if config.artifact_cleanup_enabled and cleanup is not None and not config.daily_maintenance_enabled:
        cleanup_task = asyncio.create_task(run_artifact_cleanup_forever(
            cleanup, interval_seconds=config.artifact_cleanup_interval_seconds, stop_event=stop_event,
        ))
    maintenance_task = None
    if config.daily_maintenance_enabled:
        maintenance_task = asyncio.create_task(run_daily_maintenance(maintenance, stop_event))
    return RuntimeHandles(stop_event, scheduler_task, browser_manager, enabled, archive_task, cleanup_task,
                          batches, maintenance_task)


async def stop_monitoring_runtime(handles: RuntimeHandles) -> None:
    handles.stop_event.set()
    if handles.daily_maintenance_task is not None:
        handles.daily_maintenance_task.cancel()
        with suppress(asyncio.CancelledError):
            await handles.daily_maintenance_task
    if handles.artifact_cleanup_task is not None:
        handles.artifact_cleanup_task.cancel()
        with suppress(asyncio.CancelledError):
            await handles.artifact_cleanup_task
    if handles.archive_task is not None:
        handles.archive_task.cancel()
        with suppress(asyncio.CancelledError):
            await handles.archive_task
    if handles.scheduler_task is not None:
        handles.scheduler_task.cancel()
        with suppress(asyncio.CancelledError):
            await handles.scheduler_task
    if handles.scan_batches is not None:
        await handles.scan_batches.stop()
    if handles.browser_manager is not None:
        await handles.browser_manager.close()


@asynccontextmanager
async def monitoring_lifespan(app, *, container, config: MonitoringRuntimeConfig) -> AsyncIterator[None]:
    handles = await start_monitoring_runtime(container, config)
    app.state.monitoring_runtime = handles
    try:
        yield
    finally:
        await stop_monitoring_runtime(handles)
