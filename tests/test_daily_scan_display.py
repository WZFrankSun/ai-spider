import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from app.monitoring.adapters.artifact_store_local import LocalArtifactStore
from app.monitoring.adapters.memory_repositories import MemoryArtifactRepository
from app.monitoring.adapters.mysql.engine import create_session_factory, create_sqlalchemy_engine
from app.monitoring.adapters.mysql.models import Base
from app.monitoring.adapters.mysql.repositories import SqlAlchemyScanRepository
from app.monitoring.api.routes import MonitoringContainer, create_monitoring_app
from app.monitoring.application.artifact_cleanup import ArtifactCleanup
from app.monitoring.application.ports import ArtifactRecord
from app.monitoring.domain.models import ProductScanStatus, Scan, ScanObservation
from app.monitoring.runtime_config import MonitoringRuntimeConfig


class LatestScanQueryTests(unittest.IsolatedAsyncioTestCase):
    async def test_sql_queries_return_per_product_winners_by_completion_and_id(self):
        engine = create_sqlalchemy_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        scans = SqlAlchemyScanRepository(create_session_factory(engine))
        now = datetime.now(timezone.utc)
        healthy = ProductScanStatus.HEALTHY
        fault = ProductScanStatus.TECHNICAL_FAILURE
        for key, product, status, finish in (
            ("y", "one", healthy, now - timedelta(days=1)),
            ("z", "one", fault, now),
            ("a", "one", healthy, now - timedelta(days=1)),
            ("f", "two", fault, now),
            ("excluded", "three", healthy, now),
        ):
            observation = ScanObservation(status, full_screenshot_path=f"{product}\\{key}_100%.png")
            await scans.add(Scan(key, product, status, observation, finish, finish))
        latest = await scans.latest_for_products(["one", "two"])
        reliable = await scans.latest_for_products(["one", "two"], reliable_only=True)
        self.assertEqual({key: scan.id for key, scan in latest.items()}, {"one": "z", "two": "f"})
        self.assertEqual({key: scan.id for key, scan in reliable.items()}, {"one": "y"})
        self.assertEqual(await scans.screenshot_paths({"y_100%.png"}), ["one\\y_100%.png"])


class DailyScanDisplayTests(unittest.TestCase):
    def test_shared_path_with_older_scan_or_second_index_has_no_delete_button(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            state = MonitoringContainer.demo()
            artifacts = MemoryArtifactRepository()
            state.artifact_cleanup = ArtifactCleanup(artifacts, state.alerts, LocalArtifactStore(root), scans=state.scans)
            config = MonitoringRuntimeConfig(artifact_root=root)
            now = datetime.now(timezone.utc)
            status = ProductScanStatus.HEALTHY
            with TestClient(create_monitoring_app(state, monitoring_config=config)) as client:
                for kind in ("full", "roi"):
                    (root / f"{kind}.png").write_bytes(b"fixture")
                for key, path, roi in (("current", str(root / "full.png"), "roi.png"), ("ago", "full.png", None)):
                    finish = now if key == "current" else now - timedelta(days=1)
                    observation = ScanObservation(status, full_screenshot_path=path, roi_screenshot_path=roi)
                    client.portal.call(state.scans.add, Scan(key, "DE-001", status, observation, finish, finish))
                client.portal.call(artifacts.add_many, [
                    ArtifactRecord(key, "DE-001", "DE", "amazon", "duplicate-sku", kind, path, now)
                    for key, kind, path in (("full.png", "full", "full.png"), ("roi.png", "roi", "roi.png"),
                                            ("old-id", "roi", str(root / "roi.png")))
                ])
                product = next(p for p in client.get("/api/products").json()["data"] if p["id"] == "DE-001")
                links = product["latest_scan"]["screenshots"]
                self.assertNotIn("full_artifact_id", links)
                self.assertNotIn("roi_artifact_id", links)

    def test_missing_file_and_tombstoned_file_are_unavailable_everywhere(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            state = MonitoringContainer.demo()
            artifacts = MemoryArtifactRepository()
            state.artifact_cleanup = ArtifactCleanup(artifacts, state.alerts, LocalArtifactStore(root), scans=state.scans)
            config = MonitoringRuntimeConfig(artifact_root=root)
            now = datetime.now(timezone.utc)
            status = ProductScanStatus.HEALTHY
            observation = ScanObservation(status, full_screenshot_path="full.png", roi_screenshot_path="roi.png")
            (root / "full.png").write_bytes(b"recreated file")
            with TestClient(create_monitoring_app(state, monitoring_config=config)) as client:
                client.portal.call(state.scans.add, Scan("removed", "DE-001", status, observation, now, now))
                client.portal.call(artifacts.add_many, [
                    ArtifactRecord("full.png", "DE-001", "DE", "amazon", "duplicate-sku", "full", "full.png", now, now)
                ])
                for kind in ("full", "roi"):
                    self.assertEqual(client.get(f"/api/scans/removed/screenshots/{kind}").status_code, 404)
                history, = client.get("/api/scans?product_id=DE-001").json()["data"]
                product = next(p for p in client.get("/api/products").json()["data"] if p["id"] == "DE-001")
                for row in (history, product["latest_scan"]):
                    self.assertEqual(row["screenshots"], {"full_url": None, "roi_url": None})
                self.assertEqual(client.get("/api/scans?product_id=another").json()["data"], [])

    def test_browser_shows_latest_failure_and_previous_confirmed_result(self):
        state = MonitoringContainer.demo()
        now = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
        yesterday = now - timedelta(days=1)
        risk = ProductScanStatus.INVENTORY_RISK
        fault = ProductScanStatus.TECHNICAL_FAILURE
        with TestClient(create_monitoring_app(state)) as client:
            for scan in (
                Scan("today", "DE-001", fault, ScanObservation(fault, error_message="fixture timeout"), now, now),
                Scan("yesterday", "DE-001", risk, ScanObservation(risk), yesterday, yesterday),
                Scan("other", "DE-002", fault, ScanObservation(fault), now, now),
            ):
                client.portal.call(state.scans.add, scan)
            state.scans.list_all = AsyncMock(side_effect=AssertionError("dashboard loaded every scan"))
            products = {p["id"]: p for p in client.get("/api/products").json()["data"]}
            self.assertEqual(products["DE-001"]["latest_scan"]["scan_id"], "today")
            self.assertEqual(products["DE-001"]["latest_reliable_scan"]["scan_id"], "yesterday")
            self.assertIsNone(products["DE-002"]["latest_reliable_scan"])

            def serve(route):
                response = client.get(urlsplit(route.request.url).path)
                route.fulfill(status=response.status_code, content_type=response.headers["content-type"],
                              body=response.content)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page(timezone_id="UTC")
                    page.route("http://dashboard.test/**", serve)
                    page.goto("http://dashboard.test/")
                    row = page.locator('#products [data-product-id="DE-001"]')
                    expect(row).to_contain_text("技术故障")
                    expect(row.locator("[data-last-scan]")).to_have_attribute("data-last-scan", now.isoformat())
                    reliable = row.locator("time")
                    expect(reliable).to_have_attribute("datetime", yesterday.isoformat())
                    expect(row).to_contain_text("库存异常")
                    row.get_by_label("错误原因").click()
                    expect(row).to_contain_text("fixture timeout")
                    expect(page.locator('#products [data-product-id="DE-002"]')).to_contain_text("暂无已确认结果")
                finally:
                    browser.close()
