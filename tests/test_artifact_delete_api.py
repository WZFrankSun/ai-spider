import tempfile
import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from app.monitoring.adapters.artifact_store_local import LocalArtifactStore
from app.monitoring.adapters.mysql.artifact_repository import SqlAlchemyArtifactRepository
from app.monitoring.adapters.mysql.engine import create_session_factory, create_sqlalchemy_engine
from app.monitoring.adapters.mysql.models import Base
from app.monitoring.api.routes import MonitoringContainer, create_monitoring_app
from app.monitoring.application.artifact_cleanup import ArtifactCleanup
from app.monitoring.domain.models import ProductScanStatus, Scan, ScanObservation
from app.monitoring.runtime_config import MonitoringRuntimeConfig
from test_artifact_retention import artifact


class ArtifactDeleteApiTests(unittest.TestCase):
    def test_browser_delete_only_indexed_file_and_updates_sql_marker(self):
        engine = create_sqlalchemy_engine("sqlite+aiosqlite:///:memory:")
        repository = SqlAlchemyArtifactRepository(create_session_factory(engine))
        container = MonitoringContainer.demo()

        @asynccontextmanager
        async def lifespan(app):
            try:
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)
                yield
            finally:
                await engine.dispose()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "artifacts"
            store = LocalArtifactStore(root)
            relative = "DE/scan_full.png"
            path = root / relative
            path.parent.mkdir()
            path.write_bytes(b"fixture")
            (root / "legacy.png").write_bytes(b"legacy")
            outside = root.parent / "outside.png"
            outside.write_bytes(b"protected")
            container.artifact_cleanup = ArtifactCleanup(repository, container.alerts, store, scans=container.scans)
            config = MonitoringRuntimeConfig(artifact_root=root)
            now = datetime.now(timezone.utc)
            with TestClient(create_monitoring_app(container, monitoring_config=config, lifespan=lifespan)) as client:
                client.portal.call(repository.add_many, [
                    artifact(relative, "healthy", now, product_id="DE-001"),
                    artifact("../outside.png", "technical_failure", now),
                ])
                observation = ScanObservation(ProductScanStatus.HEALTHY, full_screenshot_path=str(path))
                client.portal.call(container.scans.add, Scan("fixture-scan", "DE-001", observation.status,
                                                              observation, now, now))
                self.assertEqual(client.delete("/api/artifacts/legacy.png").status_code, 404)
                self.assertEqual(client.delete("/api/artifacts/..%2Foutside.png").status_code, 404)
                self.assertEqual(outside.read_bytes(), b"protected")
                self.assertEqual(client.get("/api/scans/fixture-scan/screenshots/full").status_code, 200)
                self.assertEqual(client.get("/api/scans").json()["data"][0]["screenshots"]["full_artifact_id"], relative)

                def serve(route):
                    req = route.request
                    url = urlsplit(req.url)
                    target = url.path + ("?" + url.query if url.query else "")
                    response = client.request(req.method, target)
                    route.fulfill(status=response.status_code, content_type=response.headers["content-type"],
                                  body=response.content)

                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch()
                    try:
                        page = browser.new_page()
                        page.route("http://artifact.test/**", serve)
                        page.goto("http://artifact.test/")
                        button = page.get_by_role("button", name="删除页面截图")
                        expect(button).to_be_visible()
                        expect(page.get_by_role("link", name="查看页面截图")).to_be_visible()
                        page.once("dialog", lambda dialog: dialog.dismiss())
                        button.click()
                        self.assertTrue(path.is_file())
                        page.once("dialog", lambda dialog: dialog.accept())
                        button.click()
                        expect(page.get_by_text("证据图片已删除")).to_be_visible()
                        expect(button).to_have_count(0)
                        expect(page.get_by_role("link", name="查看页面截图")).to_have_count(0)
                    finally:
                        browser.close()

                self.assertFalse(path.exists())
                self.assertTrue((root / "legacy.png").is_file())
                stored, = client.portal.call(repository.list_for_product, "DE-001")
                self.assertIsNotNone(stored.deleted_at)
                self.assertEqual(client.delete("/api/artifacts/DE%2Fscan_full.png").status_code, 404)
                self.assertEqual(client.get("/api/scans/fixture-scan/screenshots/full").status_code, 404)
                self.assertEqual(len(client.get("/api/scans").json()["data"]), 1)
