from __future__ import annotations

from functools import partial

from fastapi import FastAPI
from app.browser.browser_manager import BrowserManager

from app.monitoring.adapters.artifact_store_local import LocalArtifactStore
from app.monitoring.adapters.crawler_screenshot import (
    CrawlerScreenshotScanner,
    JsonScreenshotManifestSource,
)
from app.monitoring.adapters.demo_scanner import DemoScanner
from app.monitoring.adapters.memory_repositories import (
    MemoryAlertRepository,
    MemoryProductRepository,
    MemoryScanBatchRepository,
    MemoryScanRepository,
)
from app.monitoring.adapters.ocr_tesseract import TesseractOcrAdapter
from app.monitoring.adapters.playwright_scanner import PlaywrightScanner
from app.monitoring.adapters.product_catalog import JsonProductCatalogLoader
from app.monitoring.adapters.roi import JsonRoiProfileLoader
from app.monitoring.adapters.mysql.engine import create_session_factory, create_sqlalchemy_engine
from app.monitoring.adapters.mysql.artifact_repository import SqlAlchemyArtifactRepository
from app.monitoring.adapters.mysql.history_repository import SqlAlchemyHistoryRepository
from app.monitoring.adapters.mysql.repositories import (
    SqlAlchemyAlertRepository,
    SqlAlchemyProductRepository,
    SqlAlchemyScanBatchRepository,
    SqlAlchemyScanRepository,
)
from app.monitoring.api.routes import MonitoringContainer, create_monitoring_app
from app.monitoring.application.artifact_cleanup import ArtifactCleanup
from app.monitoring.application.archive_alerts import ArchiveAlerts
from app.monitoring.application.daily_maintenance import DailyMaintenance
from app.monitoring.application.delivery_diagnostics import DeliveryDiagnosticStore
from app.monitoring.application.history_cleanup import HistoryCleanup
from app.monitoring.application.phrase_matching import JsonPhraseSetLoader
from app.monitoring.application.real_observation import RealObservationFactory
from app.monitoring.application.scan_batches import ScanBatches
from app.monitoring.application.scheduled_scan import HourlyScanRunner
from app.monitoring.entrypoints.service import monitoring_lifespan
from app.monitoring.runtime_config import (
    MonitoringRuntimeConfig,
    load_monitoring_config,
    validate_real_prerequisites,
    validate_workbuddy_isolation,
)


def build_monitoring_container(config: MonitoringRuntimeConfig) -> MonitoringContainer:
    validate_workbuddy_isolation(config)
    if config.mode == "demo":
        return MonitoringContainer.demo()

    errors = validate_real_prerequisites(config)
    if errors:
        raise RuntimeError("real monitoring preflight failed: " + "; ".join(errors))

    catalog_products = JsonProductCatalogLoader().load(config.catalog_path)
    artifacts = None
    if config.database_url:
        engine = create_sqlalchemy_engine(config.database_url)
        sessions = create_session_factory(engine)
        products = SqlAlchemyProductRepository(sessions)
        scans = SqlAlchemyScanRepository(sessions)
        alerts = SqlAlchemyAlertRepository(sessions)
        artifacts = SqlAlchemyArtifactRepository(sessions)
        batches = SqlAlchemyScanBatchRepository(sessions)
    else:
        products = MemoryProductRepository(catalog_products)
        scans = MemoryScanRepository()
        alerts = MemoryAlertRepository()
        batches = MemoryScanBatchRepository()
    artifact_store = LocalArtifactStore(config.artifact_root)
    roi_loader = JsonRoiProfileLoader(config.roi_profiles_path)
    phrase_loader = JsonPhraseSetLoader(config.phrase_sets_path)
    observation_factory = RealObservationFactory(
        TesseractOcrAdapter(
            lang=config.tesseract_languages,
            timeout_seconds=config.scan_timeout_seconds,
            tesseract_cmd=config.tesseract_cmd,
            scale=config.ocr_scale,
        ),
        phrase_loader,
    )

    if config.input_mode == "manifest":
        scanner = CrawlerScreenshotScanner(
            source=JsonScreenshotManifestSource(
                config.screenshot_manifest_path,
                config.screenshot_root,
            ),
            roi_profile_loader=roi_loader,
            observation_factory=observation_factory,
            artifact_store=artifact_store,
            artifact_repository=artifacts,
        )
    else:
        scanner = PlaywrightScanner(
            observation_factory=observation_factory,
            artifact_store=artifact_store,
            artifact_repository=artifacts,
            roi_profile_loader=roi_loader,
            timeout_ms=int(config.scan_timeout_seconds * 1000),
            browser_manager=BrowserManager(
                executable_path=config.browser_executable_path,
                channel=config.browser_channel,
                args=config.browser_args,
            ),
            delivery_diagnostic_root=config.artifact_root.parent / "delivery-diagnostics",
        )

    container = MonitoringContainer.from_dependencies(
        products=products,
        scans=scans,
        alerts=alerts,
        scanner=scanner,
        mode="real",
        max_concurrency=config.max_concurrency,
    )
    container.catalog_products = catalog_products
    container.scan_batches = ScanBatches(batches, HourlyScanRunner(
        products, container.scan_product, live_only=True,
        max_concurrency=config.max_concurrency,
        per_product_timeout_seconds=config.scan_timeout_seconds,
    ))
    if config.database_url:
        container.database_engine = engine
    if artifacts is not None:
        container.artifact_cleanup = ArtifactCleanup(
            artifacts, alerts, artifact_store, scans=scans,
            retention_days=config.artifact_retention_days,
            diagnostics=DeliveryDiagnosticStore(config.artifact_root.parent / "delivery-diagnostics"),
            coordinator=container.scan_product.coordinator,
        )
        container.daily_maintenance = DailyMaintenance(
            ArchiveAlerts(alerts, retention_hours=config.alert_retention_hours),
            container.artifact_cleanup,
            HistoryCleanup(SqlAlchemyHistoryRepository(sessions), config.artifact_root,
                           container.scan_product.coordinator),
            artifact_store.root / ".daily-maintenance-last-success",
        )
    return container


def create_application(config: MonitoringRuntimeConfig | None = None) -> FastAPI:
    runtime_config = config or load_monitoring_config()
    container = build_monitoring_container(runtime_config)
    lifespan = partial(monitoring_lifespan, container=container, config=runtime_config)
    return create_monitoring_app(container, lifespan=lifespan, monitoring_config=runtime_config)
