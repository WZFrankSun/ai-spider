import asyncio
import unittest
from datetime import datetime, timezone
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from app.monitoring.api.routes import MonitoringContainer, create_monitoring_app
from app.monitoring.domain.models import ProductScanStatus, Scan, ScanObservation


class ScanWorkspaceTests(unittest.TestCase):
    def test_browser_filters_selection_and_restores_station_batch(self):
        state = MonitoringContainer.demo()
        running = asyncio.Event()
        italy_running = asyncio.Event()
        original_scan = state.scanner.scan

        async def hold_scan(product):
            await (italy_running if product.country == "IT" else running).wait()
            return await original_scan(product)

        state.scanner.scan = hold_scan
        submissions = []
        with TestClient(create_monitoring_app(state)) as client:
            products = client.get("/api/products").json()["data"]
            germany = [p for p in products if p["country"] == "DE" and p["can_batch_scan"]]
            italy = [p for p in products if p["country"] == "IT" and p["can_batch_scan"]]
            self.assertGreater(len(germany), 1)
            now = datetime.now(timezone.utc)
            first = germany[0]
            fault = ProductScanStatus.TECHNICAL_FAILURE
            client.portal.call(state.scans.add, Scan("workspace-fault", first["id"], fault,
                                                     ScanObservation(fault), now, now))

            def serve(route):
                request = route.request
                url = urlsplit(request.url)
                path = url.path + ("?" + url.query if url.query else "")
                if request.method == "POST" and url.path == "/api/scan-runs":
                    submissions.append(request.post_data_json["product_ids"])
                response = client.request(request.method, path, content=request.post_data,
                                          headers={"Content-Type": "application/json"})
                route.fulfill(status=response.status_code, content_type=response.headers["content-type"],
                              body=response.content)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page(timezone_id="UTC")
                    page.route("http://workspace.test/**", serve)
                    page.goto("http://workspace.test/")
                    expect(page.get_by_text("今日技术故障 · 待补扫")).to_be_visible()
                    page.get_by_text("今日技术故障 · 待补扫").click()
                    expect(page.locator("#products [data-product-id]")).to_have_count(1)
                    page.get_by_role("button", name="清除筛选").click()
                    page.locator("#never-scanned").check()
                    expect(page.locator("#products [data-product-id]")).to_have_count(len(products) - 1)
                    page.locator("#never-scanned").uncheck()
                    page.locator("#country-filter").select_option("DE")
                    page.locator("#scan-select").click()
                    expect(page.locator("#scan-selected")).to_be_disabled()
                    page.locator("#scan-select-visible").check()
                    expect(page.locator("#scan-selected")).to_have_text(f"扫描所选 {len(germany)} 件")
                    page.locator("#sku-filter").fill(first["sku"])
                    expect(page.locator("#scan-selected")).to_have_text("扫描所选 1 件")
                    expect(page.locator("#scan-all")).to_have_text(f"扫描德国站全部 {len(germany)} 件")
                    page.once("dialog", lambda dialog: dialog.accept())
                    page.locator("#scan-all").click()
                    expect(page.locator("#batch-sidebar")).to_contain_text("德国站 扫描中")
                    row = page.locator(f'#products [data-product-id="{first["id"]}"]')
                    expect(row).to_contain_text("扫描中")
                    expect(row).to_contain_text("最近完成")
                    self.assertEqual(set(submissions[0]), {p["id"] for p in germany})
                    page.locator("#country-filter").select_option("IT")
                    page.locator("#sku-filter").fill("")
                    expect(page.locator("#scan-all")).to_be_enabled()
                    page.once("dialog", lambda dialog: dialog.accept())
                    page.locator("#scan-all").click()
                    expect(page.locator("#batch-notice")).to_contain_text("本站等待中")
                    expect(page.locator("#batch-result")).to_be_hidden()
                    expect(page.locator("#pending-batches")).to_contain_text("意大利站 等待中")
                    expect(page.locator("#products .record-state").filter(has_text="扫描中")).to_have_count(0)
                    self.assertEqual(set(submissions[1]), {p["id"] for p in italy})
                    page.get_by_role("button", name="扫描历史", exact=True).click()
                    expect(page.locator("#scan-history")).to_contain_text(first["sku"])
                    expect(page.locator("#batch-sidebar")).to_be_visible()
                    page.reload()
                    expect(page.locator("#batch-sidebar")).to_contain_text("德国站 扫描中")
                    expect(page.locator("#pending-batches")).to_contain_text("意大利站 等待中")
                    page.locator("#country-filter").select_option("DE")
                    expect(page.locator("#scan-all")).to_be_disabled()
                    client.portal.call(running.set)
                    expect(page.locator("#batch-sidebar")).to_contain_text("意大利站 扫描中", timeout=10000)
                    expect(page.locator("#pending-batches")).to_be_hidden()
                    client.portal.call(italy_running.set)
                    expect(page.locator("#batch-sidebar")).to_contain_text("扫描完成", timeout=10000)
                    page.locator("#scan-select").click()
                    page.locator("#products [data-scan-choice]").first.check()
                    with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/api/scan-runs")) as post:
                        page.locator("#scan-selected").click()
                    self.assertEqual(post.value.status, 202)
                    expect(page.locator("#batch-sidebar")).to_contain_text("扫描完成", timeout=10000)
                    self.assertEqual(len(submissions), 3)
                    self.assertEqual(len(submissions[2]), 1)
                finally:
                    client.portal.call(running.set)
                    client.portal.call(italy_running.set)
                    browser.close()
