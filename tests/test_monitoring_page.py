import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import update

from app.monitoring.adapters.mysql.engine import create_session_factory, create_sqlalchemy_engine
from app.monitoring.adapters.mysql.models import AlertModel, Base
from app.monitoring.adapters.mysql.repositories import SqlAlchemyAlertRepository
from app.monitoring.api.routes import MonitoringContainer, create_monitoring_app
from app.monitoring.domain.models import Alert, AlertStatus, AlertType


class MonitoringPageTests(unittest.TestCase):
    def test_browser_confirms_archive_and_refreshes_both_lists(self):
        engine = create_sqlalchemy_engine("sqlite+aiosqlite:///:memory:")
        repository = SqlAlchemyAlertRepository(create_session_factory(engine))
        container = MonitoringContainer.demo()
        container.alerts = repository
        alert = Alert("alert-archive-fixture", AlertType.PRODUCT_ADD_TO_CART_MISSING,
                      AlertStatus.RESOLVED, "DE-001", metadata={"source": "fixture"})

        async def seed_old_alert():
            await repository.save(alert)
            async with engine.begin() as connection:
                await connection.execute(update(AlertModel).where(AlertModel.id == alert.id).values(
                    updated_at=datetime.now(timezone.utc) - timedelta(hours=13)
                ))

        @asynccontextmanager
        async def lifespan(app):
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            try:
                yield
            finally:
                await engine.dispose()

        with TestClient(create_monitoring_app(container, lifespan=lifespan)) as client:
            client.portal.call(seed_old_alert)
            self.assertEqual(client.post("/api/alerts/archive").json()["data"]["archived_count"], 1)
            alert.failure_count = 4
            alert.product_id = 'DE-003'
            client.portal.call(seed_old_alert)

            def serve(route):
                request = route.request
                url = urlsplit(request.url)
                path = url.path + ("?" + url.query if url.query else "")
                response = client.request(request.method, path)
                route.fulfill(status=response.status_code,
                              content_type=response.headers["content-type"], body=response.content)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page()
                    page.route("http://archive.test/**", serve)
                    page.goto("http://archive.test/")
                    page.get_by_role("button", name="告警事件", exact=True).click()
                    page.locator("#alert-filter").select_option("closed")
                    expect(page.locator("#alerts")).to_contain_text("DE-SKU-003")
                    page.locator("#alerts-view").get_by_label("SKU", exact=True).select_option("DE-SKU-003")
                    expect(page.locator("#alerts")).to_contain_text("DE-SKU-003")
                    page.get_by_role("button", name="告警归档", exact=True).click()
                    archived = page.locator("#archived-alert-rows tr")
                    expect(archived).to_have_count(1)
                    expect(archived.first).to_contain_text("DE-SKU-001")

                    page.get_by_role("button", name="告警事件", exact=True).click()
                    button = page.get_by_role("button", name="归档已终结告警")
                    page.once("dialog", lambda dialog: dialog.dismiss())
                    button.click()
                    self.assertIsNotNone(client.portal.call(repository.get, alert.id))

                    prompts = []

                    def confirm(dialog):
                        prompts.append(dialog.message)
                        dialog.accept()

                    page.once("dialog", confirm)
                    button.click()
                    expect(page.get_by_text("已归档 1 条告警")).to_be_visible()
                    expect(page.locator("#alerts")).not_to_contain_text("DE-SKU-003")
                    page.get_by_role("button", name="告警归档", exact=True).click()
                    expect(archived).to_have_count(2)
                    expect(archived.first).to_contain_text("超过保留期")
                    archive_view = page.locator("#alert-archives")
                    expect(archive_view.get_by_role("columnheader", name="最近扫描")).to_be_visible()
                    archive_view.get_by_label("SKU", exact=True).select_option("DE-SKU-001")
                    expect(archived).to_have_count(1)
                    expect(archived.first).to_contain_text("DE-SKU-001")
                    archive_view.get_by_role("button", name="清除筛选").click()
                    expect(archived).to_have_count(2)
                    self.assertIn("不可撤销", prompts[0])
                    self.assertIsNone(client.portal.call(repository.get, alert.id))
                    rows = client.portal.call(repository.list_archived)
                    self.assertEqual([row.alert_id for row in rows], [alert.id, alert.id])
                    self.assertEqual([row.failure_count for row in rows], [4, 1])
                finally:
                    browser.close()

    def test_page_contains_state_controls_and_tables(self):
        client = TestClient(create_monitoring_app())

        response = client.get("/")
        html = response.text

        self.assertEqual(response.status_code, 200)
        for text in (
            "not_scanned",
            "scanning",
            "healthy",
            "inventory_risk",
            "technical_failure",
            "演示结果",
            "商品扫描",
            "告警事件",
            'data-view="archives"',
            'id="archive-terminal-alerts"',
            'id="alert-archives"',
            "标记已处理并验证",
            "错误原因",
            "data-product-id",
            'id="toast-region"',
            "aria-live",
            "data-operation",
            "data-delete-artifact",
            "删除后该证据图片不可恢复",
            "data-last-scan",
            "data-scan-duration",
            "AbortController",
            "showToast",
            "NETWORK_ERROR_MESSAGE",
            "prefers-reduced-motion",
        ):
            self.assertIn(text, html)

    def test_page_removes_runtime_banner(self):
        html = TestClient(create_monitoring_app()).get("/").text
        self.assertNotIn('id="monitoring-status"', html)
        self.assertNotIn("前置条件", html)
        self.assertNotIn("扫描航线", html)

    def test_real_page_excludes_demo_controls(self):
        container = MonitoringContainer.demo()
        container.mode = "real"
        client = TestClient(create_monitoring_app(container))
        html = client.get("/").text
        self.assertNotIn("演示结果", html)
        self.assertNotIn("/demo-result", html)
        self.assertIn("查看历史", html)
        self.assertEqual(client.post("/api/products/example/demo-result", json={"result": "healthy"}).status_code, 404)

    def test_page_contains_ocr_evidence_and_screenshot_columns(self):
        html = TestClient(create_monitoring_app()).get("/").text
        self.assertIn("OCR 证据", html)
        self.assertIn("截图证据", html)


if __name__ == "__main__":
    unittest.main()
