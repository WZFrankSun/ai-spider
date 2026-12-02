import io
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock

from PIL import Image, ImageDraw
from datetime import datetime

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from app.monitoring.adapters.playwright_scanner import (
    PlaywrightScanner,
    ScanErrorCode,
)
from app.monitoring.application.ports import ArtifactRef
from app.monitoring.adapters.ocr_tesseract import OcrError
from app.monitoring.domain.models import Product, ProductScanStatus, ScanObservation


def product() -> Product:
    return Product(
        id="DE-001",
        country="DE",
        platform="amazon",
        sku="SKU-001",
        url="https://example.test/product",
        page_type="product_detail",
        roi_profile_id="default",
    )


def evidence_png(*, blank=False, header_only=False):
    image = Image.new("RGB", (200, 120), "white")
    if not blank:
        top = 0 if header_only else 35
        ImageDraw.Draw(image).rectangle((20, top, 160, top + 16), fill="black")
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


class FakePage:
    def __init__(self, *, goto_error=None, selector_error=None, screenshot_error=None):
        self.goto_error = goto_error
        self.selector_error = selector_error
        self.screenshot_error = screenshot_error
        self.goto_calls = []
        self.waited_selectors = []
        self.screenshot_calls = 0

    async def goto(self, url, **kwargs):
        self.goto_calls.append((url, kwargs))
        if self.goto_error:
            raise self.goto_error

    async def wait_for_selector(self, selector, **kwargs):
        self.waited_selectors.append((selector, kwargs))
        if self.selector_error:
            raise self.selector_error

    async def screenshot(self, **kwargs):
        self.screenshot_calls += 1
        if self.screenshot_error:
            raise self.screenshot_error
        return evidence_png()

    async def title(self):
        return "Example product"


class FakeSession:
    def __init__(self, page):
        self.page = page
        self.session_id = "session-1"


class FakeBrowserManager:
    def __init__(self, page, *, start_error=None):
        self.page = page
        self.start_error = start_error
        self.started = False
        self.created = []
        self.closed = []

    async def start(self):
        if self.start_error:
            raise self.start_error
        self.started = True

    async def create_session(self, **kwargs):
        self.created.append(kwargs)
        return FakeSession(self.page)

    async def close_session(self, session_id):
        self.closed.append(session_id)


class RecordingArtifactStore:
    def __init__(self):
        self.saved = []

    async def save(self, content, metadata):
        self.saved.append((content, metadata))
        return ArtifactRef(
            artifact_id=f"{metadata.artifact_type}-1.png",
            path=f"/tmp/{metadata.artifact_type}-1.png",
        )

    async def delete(self, artifact_id):
        return None


class FakeRoiProfileLoader:
    def load(self, profile_id):
        return {"profile_id": profile_id}


class FakeRoiCropper:
    async def crop(self, screenshot, profile, page=None):
        return evidence_png()


class FakeProfile:
    browser = {"viewport": {"width": 1200, "height": 800}, "locale": "de-DE"}

    def resolve_ready_selectors(self, url):
        return ["#productTitle"]


class FakeRegistry:
    @classmethod
    def load(cls, name):
        return FakeProfile()


def healthy_observation(current_product, page, screenshot):
    return ScanObservation(
        status=ProductScanStatus.HEALTHY,
        ocr_text="Add to cart",
        matched_phrase="Add to cart",
        confidence=0.99,
    )


class PlaywrightScannerTests(unittest.IsolatedAsyncioTestCase):
    def build(self, page, *, observation_factory=healthy_observation, start_error=None):
        manager = FakeBrowserManager(page, start_error=start_error)
        scanner = PlaywrightScanner(
            browser_manager=manager,
            delivery_diagnostic_root=self.enterContext(TemporaryDirectory()),
            platform_registry=FakeRegistry,
            observation_factory=observation_factory,
            timeout_ms=1234,
        )
        scanner._configure_delivery = AsyncMock(return_value=None)
        return scanner, manager

    async def test_successful_page_scan_returns_observation_and_closes_session(self):
        page = FakePage()
        scanner, manager = self.build(page)

        observation = await scanner.scan(product())

        self.assertEqual(observation.status, ProductScanStatus.HEALTHY)
        self.assertEqual([url for url, _ in page.goto_calls], [product().url])
        self.assertEqual(observation.matched_phrase, "Add to cart")
        self.assertIsInstance(observation.started_at, datetime)
        self.assertIsInstance(observation.finished_at, datetime)
        self.assertLessEqual(observation.started_at, observation.finished_at)
        self.assertTrue(manager.started)
        self.assertEqual(manager.created[0]["locale"], "de-DE")
        self.assertEqual(manager.closed, ["session-1"])

    async def test_continues_shopping_before_validating_the_product_page(self):
        from unittest.mock import AsyncMock, Mock

        page = FakePage()
        button = Mock()
        button.wait_for = AsyncMock(side_effect=[None, None, PlaywrightTimeoutError("no second gate")])
        button.click = AsyncMock()
        selector = 'button:text-is("Weiter shoppen")'
        page.locator = Mock(return_value=Mock(first=button))
        original_wait = page.wait_for_selector

        async def wait_for_selector(*args, **kwargs):
            button.click.assert_awaited_once()
            await original_wait(*args, **kwargs)

        page.wait_for_selector = wait_for_selector
        scanner, _ = self.build(page)
        profile = FakeProfile()
        profile.location = {"continue_selectors": [selector]}
        scanner.platform_registry = Mock()
        scanner.platform_registry.load.return_value = profile

        observation = await scanner.scan(product())

        self.assertEqual(observation.status, ProductScanStatus.HEALTHY)
        page.locator.assert_any_call(selector + ":visible")
        self.assertEqual([url for url, _ in page.goto_calls], [product().url] * 2)

    def test_amazon_continue_selectors_cover_italian_alternate_label(self):
        from app.platforms.registry import PlatformRegistry

        selectors = PlatformRegistry.load("amazon").location["continue_selectors"]
        self.assertIn('button:text-is("Continua con gli acquisti")', selectors)
        self.assertIn('input[type="submit"][value="Continua con gli acquisti"]', selectors)

    async def test_scan_waits_for_title_or_continue_shopping_with_button_priority(self):
        from unittest.mock import Mock, call

        for scenario in ("title", "both", "timeout"):
            with self.subTest(scenario=scenario):
                page = FakePage()
                button = Mock(wait_for=AsyncMock(), click=AsyncMock())
                button.is_visible = AsyncMock(side_effect=[True, False] if scenario == "both" else [False])
                signal = Mock(wait_for=AsyncMock(
                    side_effect=PlaywrightTimeoutError("no title or button") if scenario == "timeout" else None,
                ))
                page.locator = {
                    "#continue:visible": Mock(first=button),
                    "#continue:visible, #productTitle:visible": Mock(first=signal),
                }.__getitem__
                scanner, _ = self.build(page)
                scanner.timeout_ms = 30_000
                profile = FakeProfile()
                profile.location = {"continue_selectors": ["#continue"]}
                profile.selectors = {"product_title": "#productTitle"}
                scanner.platform_registry = Mock()
                scanner.platform_registry.load.return_value = profile

                observation = await scanner.scan(product())

                self.assertEqual(observation.status, ProductScanStatus.HEALTHY, observation.error_message)
                if scenario == "both":
                    button.click.assert_awaited_once_with(timeout=10_000)
                    button.wait_for.assert_awaited_once_with(state="hidden", timeout=10_000)
                    self.assertEqual(signal.wait_for.await_args_list, [call(state="visible", timeout=10_000)] * 2)
                    self.assertEqual([url for url, _ in page.goto_calls], [product().url] * 2)
                else:
                    button.click.assert_not_awaited()
                    button.wait_for.assert_not_awaited()
                    signal.wait_for.assert_awaited_once_with(state="visible", timeout=10_000)
                    self.assertEqual([url for url, _ in page.goto_calls], [product().url])
                scanner._configure_delivery.assert_awaited_once()

    async def test_handles_homepage_cookie_before_reopening_original_product(self):
        from unittest.mock import AsyncMock, Mock

        current_product = product()
        current_product.url = "https://www.amazon.de/dp/B07Q3DYMRD"
        for landing in ("https://www.amazon.de/interstitial", "https://www.amazon.de/", current_product.url):
            with self.subTest(landing=landing):
                page = FakePage()
                page.url = current_product.url
                original_goto = page.goto

                async def goto(url, **kwargs):
                    await original_goto(url, **kwargs)
                    page.url = url

                async def click_continue(**kwargs):
                    page.url = landing

                async def reject_cookie(**kwargs):
                    on_homepage = landing == "https://www.amazon.de/"
                    self.assertEqual(len(page.goto_calls), 1 if on_homepage else 2)
                    self.assertEqual(page.url, landing if on_homepage else current_product.url)

                page.goto = goto
                button = Mock(
                    wait_for=AsyncMock(side_effect=[None, None, PlaywrightTimeoutError("no second gate")]),
                    click=AsyncMock(side_effect=click_continue),
                )
                reject = Mock(click=AsyncMock(side_effect=reject_cookie), wait_for=AsyncMock(
                    side_effect=[None, None] + [PlaywrightTimeoutError("already dismissed")] * 3
                ))
                page.locator = lambda selector: Mock(first=reject if selector == "#reject" else button)
                scanner, _ = self.build(page)
                profile = FakeProfile()
                profile.location = {"continue_selectors": ["#continue"]}
                profile.cookies = {"reject": "#reject"}
                scanner.platform_registry = Mock()
                scanner.platform_registry.load.return_value = profile

                result = await scanner.scan(current_product)

                self.assertEqual(result.status, ProductScanStatus.HEALTHY, result.error_message)
                button.click.assert_awaited_once()
                reject.click.assert_awaited_once()
                self.assertEqual([url for url, _ in page.goto_calls], [current_product.url] * 2)

    async def test_reopens_product_once_after_interrupted_homepage_navigation(self):
        from unittest.mock import AsyncMock
        from playwright.async_api import Error

        url = "https://www.amazon.de/dp/B07Q3DYMRD"
        page = FakePage()
        page.url = "https://www.amazon.de/"
        page.goto = AsyncMock(side_effect=[Error("interrupted by another navigation"), None])
        page.wait_for_load_state = AsyncMock()
        scanner, _ = self.build(page)

        await scanner._reopen_product(page, url)

        self.assertEqual(page.goto.await_count, 2)
        page.wait_for_load_state.assert_awaited_once()

    async def test_reopens_product_once_after_aborted_navigation_from_intermediate_page(self):
        from playwright.async_api import Error

        url = "https://www.amazon.de/dp/B07Q3DYMRD"
        page = FakePage()
        page.url = "https://www.amazon.de/interstitial"
        page.goto = AsyncMock(side_effect=[Error("net::ERR_ABORTED"), None])
        page.wait_for_load_state = AsyncMock()
        scanner, _ = self.build(page)

        await scanner._reopen_product(page, url)

        self.assertEqual([call.args[0] for call in page.goto.await_args_list], [url, url])
        page.wait_for_load_state.assert_awaited_once()

    async def test_rechecks_cookies_after_product_page_loads(self):
        from unittest.mock import AsyncMock, Mock

        page = FakePage()
        page.url = "https://example.test/product"
        reject = Mock(
            wait_for=AsyncMock(side_effect=[PlaywrightTimeoutError("not ready"), None, None]),
            click=AsyncMock(),
        )
        page.locator = Mock(return_value=Mock(first=reject))
        scanner, _ = self.build(page)
        profile = FakeProfile()
        profile.cookies = {"reject": "#sp-cc-rejectall-link"}
        scanner.platform_registry = Mock()
        scanner.platform_registry.load.return_value = profile

        result = await scanner.scan(product())

        self.assertEqual(result.status, ProductScanStatus.HEALTHY)
        reject.click.assert_awaited_once()
        self.assertEqual(reject.wait_for.await_count, 3)

    async def test_clicks_cookie_button_that_appears_after_three_seconds(self):
        async def wait_for(*, state, timeout):
            if state == "visible" and timeout < 3000:
                raise PlaywrightTimeoutError("button appears after three seconds")

        result, reject = await self.scan_with_cookie_wait(wait_for)

        self.assertEqual(result.status, ProductScanStatus.HEALTHY)
        self.assertIsNone(result.error_message)
        reject.wait_for.assert_any_await(state="visible", timeout=6000)
        self.assertEqual(reject.click.await_count, 2)

    async def test_missing_cookie_panel_is_diagnostic_only(self):
        async def wait_for(*, state, timeout):
            raise PlaywrightTimeoutError("no cookie panel")

        result, reject = await self.scan_with_cookie_wait(wait_for)

        self.assertEqual(result.status, ProductScanStatus.HEALTHY)
        self.assertIn("首次访问：Cookie 面板未出现", result.error_message)
        self.assertIn("商品页就绪后：Cookie 面板未出现", result.error_message)
        self.assertIn("https://example.test/product", result.error_message)
        self.assertNotIn("private-query-value", result.error_message)
        reject.click.assert_not_awaited()

    async def test_cookie_panel_that_stays_visible_is_diagnostic_only(self):
        async def wait_for(*, state, timeout):
            if state == "hidden":
                raise PlaywrightTimeoutError("panel stayed visible")

        result, reject = await self.scan_with_cookie_wait(wait_for)

        self.assertEqual(result.status, ProductScanStatus.HEALTHY)
        self.assertIn("Cookie 拒绝按钮点击后未消失", result.error_message)
        reject.wait_for.assert_any_await(state="hidden", timeout=5000)

    async def test_cookie_diagnostic_precedes_technical_failure(self):
        async def wait_for(*, state, timeout):
            raise PlaywrightTimeoutError("no cookie panel")

        result, _ = await self.scan_with_cookie_wait(
            wait_for, selector_error=PlaywrightTimeoutError("title missing")
        )

        self.assertEqual(result.error_code, ScanErrorCode.READY_SELECTOR_MISSING)
        self.assertTrue(result.error_message.startswith("首次访问：Cookie 面板未出现"))
        self.assertIn("title missing", result.error_message)

    async def scan_with_cookie_wait(self, wait_for, *, selector_error=None):
        from unittest.mock import Mock

        page = FakePage(selector_error=selector_error)
        page.url = "https://example.test/product?session=private-query-value#fragment"
        reject = Mock(wait_for=AsyncMock(side_effect=wait_for), click=AsyncMock())
        page.locator = Mock(return_value=Mock(first=reject))
        scanner, _ = self.build(page)
        scanner.timeout_ms = 30_000
        profile = FakeProfile()
        profile.cookies = {"reject": "#sp-cc-rejectall-link"}
        scanner.platform_registry = Mock()
        scanner.platform_registry.load.return_value = profile
        return await scanner.scan(product()), reject

    async def test_continue_shopping_failure_preserves_diagnostic_screenshot(self):
        from unittest.mock import AsyncMock, Mock

        page = FakePage()
        button = Mock(
            wait_for=AsyncMock(),
            click=AsyncMock(side_effect=PlaywrightTimeoutError("click timed out")),
        )
        page.locator = Mock(return_value=Mock(first=button))
        scanner, _ = self.build(page)
        scanner.artifact_store = RecordingArtifactStore()
        profile = FakeProfile()
        profile.location = {"continue_selectors": ['button:text-is("Weiter shoppen")']}
        scanner.platform_registry = Mock()
        scanner.platform_registry.load.return_value = profile

        observation = await scanner.scan(product())

        self.assertEqual(observation.status, ProductScanStatus.TECHNICAL_FAILURE)
        self.assertEqual(observation.error_code, ScanErrorCode.READY_SELECTOR_FAILED)
        self.assertEqual(observation.full_screenshot_path, "/tmp/full-1.png")
        self.assertEqual(page.waited_selectors, [])

    async def test_continue_shopping_handles_one_gate_reappearance_after_reopening(self):
        from unittest.mock import AsyncMock, Mock, call

        page = FakePage()
        button = Mock(
            wait_for=AsyncMock(side_effect=[None, None, None, None, PlaywrightTimeoutError("gate cleared")]),
            click=AsyncMock(),
        )
        page.locator = Mock(return_value=Mock(first=button))
        scanner, _ = self.build(page)
        scanner.timeout_ms = 30_000
        profile = FakeProfile()
        profile.location = {"continue_selectors": ["#continue"]}
        scanner.platform_registry = Mock()
        scanner.platform_registry.load.return_value = profile

        observation = await scanner.scan(product())

        self.assertEqual(observation.status, ProductScanStatus.HEALTHY)
        self.assertEqual(button.click.await_args_list, [call(timeout=10_000)] * 2)
        self.assertEqual(button.wait_for.await_args_list, [
            call(state="visible", timeout=10_000),
            call(state="hidden", timeout=10_000),
            call(state="visible", timeout=10_000),
            call(state="hidden", timeout=10_000),
            call(state="visible", timeout=10_000),
        ])
        self.assertEqual([url for url, _ in page.goto_calls], [product().url] * 3)

    async def test_continue_shopping_stops_scan_when_click_leaves_gate_visible(self):
        from unittest.mock import AsyncMock, Mock

        page = FakePage()
        button = Mock(wait_for=AsyncMock(side_effect=[None, PlaywrightTimeoutError("still visible")]), click=AsyncMock())
        page.locator = Mock(return_value=Mock(first=button))
        scanner, _ = self.build(page)
        scanner.artifact_store = RecordingArtifactStore()
        profile = FakeProfile()
        profile.location = {"continue_selectors": ["#continue"]}
        scanner.platform_registry = Mock()
        scanner.platform_registry.load.return_value = profile

        observation = await scanner.scan(product())

        self.assertEqual(observation.status, ProductScanStatus.TECHNICAL_FAILURE)
        self.assertEqual(observation.error_code, ScanErrorCode.READY_SELECTOR_MISSING)
        self.assertEqual(observation.full_screenshot_path, "/tmp/full-1.png")
        self.assertEqual(page.waited_selectors, [])
        self.assertEqual([url for url, _ in page.goto_calls], [product().url])

    async def test_navigation_timeout_maps_to_technical_failure(self):
        scanner, manager = self.build(FakePage(goto_error=PlaywrightTimeoutError("timed out")))

        observation = await scanner.scan(product())

        self.assertEqual(observation.status, ProductScanStatus.TECHNICAL_FAILURE)
        self.assertEqual(observation.error_code, ScanErrorCode.NAVIGATION_TIMEOUT)
        self.assertIsNotNone(observation.started_at)
        self.assertIsNotNone(observation.finished_at)
        self.assertEqual(manager.closed, ["session-1"])

    async def test_missing_ready_selector_maps_to_technical_failure(self):
        page = FakePage(selector_error=PlaywrightTimeoutError("selector missing"))
        scanner, _ = self.build(page)
        scanner.timeout_ms = 120_000
        scanner.artifact_store = RecordingArtifactStore()

        observation = await scanner.scan(product())

        self.assertEqual(observation.status, ProductScanStatus.TECHNICAL_FAILURE)
        self.assertEqual(observation.error_code, ScanErrorCode.READY_SELECTOR_MISSING)
        self.assertEqual(page.waited_selectors[0][1]["timeout"], 10_000)
        self.assertEqual(observation.full_screenshot_path, "/tmp/full-1.png")
        self.assertEqual(page.screenshot_calls, 1)

    async def test_rechecks_visible_title_and_recaptures_header_only_page(self):
        from unittest.mock import AsyncMock

        page = FakePage()
        page.screenshot = AsyncMock(side_effect=[evidence_png(header_only=True), evidence_png()])
        scanner, _ = self.build(page)
        scanner._configure_delivery = AsyncMock(return_value=None)

        current = product()
        observation = await scanner.scan(current)

        scanner._configure_delivery.assert_awaited_once()
        self.assertEqual(observation.status, ProductScanStatus.HEALTHY)
        self.assertEqual(page.screenshot.await_count, 2)
        self.assertEqual([options["state"] for _, options in page.waited_selectors],
                         ["attached", "visible", "visible"])

    async def test_header_only_page_twice_is_technical_failure(self):
        from unittest.mock import AsyncMock

        page = FakePage()
        page.screenshot = AsyncMock(return_value=evidence_png(header_only=True))
        factory = AsyncMock()
        scanner, _ = self.build(page, observation_factory=factory)
        scanner.artifact_store = RecordingArtifactStore()

        observation = await scanner.scan(product())

        self.assertEqual(observation.error_code, ScanErrorCode.SCREENSHOT_BLANK)
        self.assertEqual(observation.status, ProductScanStatus.TECHNICAL_FAILURE)
        self.assertIsNotNone(observation.full_screenshot_path)
        self.assertEqual(page.screenshot.await_count, 2)
        factory.assert_not_called()

    async def test_blank_roi_after_two_attempts_never_runs_ocr(self):
        from unittest.mock import AsyncMock

        page = FakePage()
        factory = AsyncMock()
        scanner, _ = self.build(page, observation_factory=factory)
        scanner._configure_delivery = AsyncMock(return_value=None)
        scanner.roi_profile_loader = FakeRoiProfileLoader()
        scanner.roi_cropper = FakeRoiCropper()
        scanner.roi_cropper.crop = AsyncMock(return_value=evidence_png(blank=True))
        scanner.artifact_store = RecordingArtifactStore()

        observation = await scanner.scan(product())

        self.assertEqual(observation.error_code, ScanErrorCode.ROI_BLANK)
        self.assertEqual(observation.status, ProductScanStatus.TECHNICAL_FAILURE)
        self.assertEqual(scanner.roi_cropper.crop.await_count, 2)
        self.assertIsNotNone(observation.roi_screenshot_path)
        factory.assert_not_called()

    async def test_screenshot_failure_maps_to_technical_failure(self):
        scanner, _ = self.build(FakePage(screenshot_error=OSError("disk full")))

        observation = await scanner.scan(product())

        self.assertEqual(observation.status, ProductScanStatus.TECHNICAL_FAILURE)
        self.assertEqual(observation.error_code, ScanErrorCode.SCREENSHOT_FAILED)

    async def test_page_success_without_result_factory_is_not_reported_as_healthy(self):
        scanner, _ = self.build(FakePage(), observation_factory=None)

        observation = await scanner.scan(product())

        self.assertEqual(observation.status, ProductScanStatus.TECHNICAL_FAILURE)
        self.assertEqual(observation.error_code, ScanErrorCode.OCR_NOT_CONFIGURED)

    async def test_observation_factory_preserves_ocr_error_code(self):
        def factory(current_product, page, screenshot):
            raise OcrError("OCR_TIMEOUT", "timed out")

        scanner, _ = self.build(FakePage(), observation_factory=factory)

        observation = await scanner.scan(product())

        self.assertEqual(observation.status, ProductScanStatus.TECHNICAL_FAILURE)
        self.assertEqual(observation.error_code, "OCR_TIMEOUT")

    async def test_full_and_roi_artifacts_are_saved_and_roi_is_sent_to_factory(self):
        page = FakePage()
        scanner, manager = self.build(FakePage())
        artifact_store = RecordingArtifactStore()
        received = []

        def factory(current_product, current_page, image):
            received.append(image)
            return healthy_observation(current_product, current_page, image)

        scanner = PlaywrightScanner(
            browser_manager=manager,
            delivery_diagnostic_root=self.enterContext(TemporaryDirectory()),
            platform_registry=FakeRegistry,
            observation_factory=factory,
            artifact_store=artifact_store,
            roi_profile_loader=FakeRoiProfileLoader(),
            roi_cropper=FakeRoiCropper(),
        )

        scanner._configure_delivery = AsyncMock(return_value=None)
        observation = await scanner.scan(product())

        self.assertEqual(observation.status, ProductScanStatus.HEALTHY)
        self.assertEqual(received, [evidence_png()])
        self.assertEqual([item[1].artifact_type for item in artifact_store.saved], ["full", "roi"])
        self.assertEqual(observation.full_screenshot_path, "/tmp/full-1.png")
        self.assertEqual(observation.roi_screenshot_path, "/tmp/roi-1.png")
        self.assertEqual(manager.closed, ["session-1"])


class DeliverySetupTests(unittest.IsolatedAsyncioTestCase):
    """配送邮编校验失败必须在扫描商品之前停止。"""

    def build(self, page, *, delivery_timeout_ms=20000):
        manager = FakeBrowserManager(page)
        scanner = PlaywrightScanner(
            browser_manager=manager,
            delivery_diagnostic_root=self.enterContext(TemporaryDirectory()),
            platform_registry=FakeRegistry,
            observation_factory=healthy_observation,
            artifact_store=RecordingArtifactStore(),
            roi_profile_loader=FakeRoiProfileLoader(),
            roi_cropper=FakeRoiCropper(),
            delivery_timeout_ms=delivery_timeout_ms,
        )
        return scanner

    @staticmethod
    def delivery_product(**kwargs) -> Product:
        fields = {
            "id": "DE-001",
            "country": "DE",
            "platform": "amazon",
            "sku": "SKU-001",
            "url": "https://example.test/product",
            "page_type": "product_detail",
            "roi_profile_id": "default",
        }
        fields.update(kwargs)
        return Product(**fields)

    def test_postal_code_uses_country_default(self):
        scanner = self.build(FakePage())
        current = self.delivery_product(country="IT")
        self.assertEqual(scanner._resolve_postal_code(current), "00174")

    async def test_compact_british_postal_readback_succeeds(self):
        error, header = await self.check_british_postal_readback("London SW1A1AA")
        self.assertIsNone(error)
        header.wait_for.assert_awaited_once_with(state="visible", timeout=5000)

    async def test_wrong_british_postal_readback_reports_visible_text(self):
        error, _ = await self.check_british_postal_readback("London SW1A1AB")
        self.assertIn("页头仍显示：London SW1A1AB", error)

    async def test_missing_delivery_header_reports_not_visible(self):
        error, header = await self.check_british_postal_readback(None)
        self.assertIn("页头配送栏未显示", error)
        self.assertNotIn("页头仍显示", error)
        header.inner_text.assert_not_awaited()

    async def test_compact_british_postal_input_continues_to_header_readback(self):
        error, header = await self.check_british_postal_readback(
            "London SW1A1AA", input_value="SW1A1AA"
        )
        self.assertIsNone(error)
        header.wait_for.assert_awaited_once()

    async def test_wrong_british_postal_input_reports_expected_and_actual_values(self):
        error, header = await self.check_british_postal_readback(
            "London SW1A1AA", input_value="SW1A1AB"
        )
        self.assertIn("expected='SW1A 1AA'", error)
        self.assertIn("actual='SW1A1AB'", error)
        header.wait_for.assert_not_awaited()

    async def test_waits_for_delayed_delivery_input(self):
        error, header = await self.check_british_postal_readback(
            "London SW1A1AA", delayed_input=True
        )
        self.assertIsNone(error)
        header.wait_for.assert_awaited_once()

    async def test_missing_delivery_input_reports_failure(self):
        error, header = await self.check_british_postal_readback(
            "London SW1A1AA", missing_input=True
        )
        self.assertIn("postal input not found or not visible", error)
        header.wait_for.assert_not_awaited()

    async def test_fallback_skips_hidden_postal_input(self):
        from unittest.mock import Mock

        hidden = Mock(get_attribute=AsyncMock(return_value="postal"), is_visible=AsyncMock(return_value=False))
        visible = Mock(get_attribute=AsyncMock(return_value="postal"), is_visible=AsyncMock(return_value=True))
        candidates = Mock(count=AsyncMock(return_value=2), nth=lambda index: (hidden, visible)[index])
        dialog = Mock(count=AsyncMock(return_value=1), locator=Mock(return_value=candidates))
        page = Mock(locator=Mock(return_value=Mock(last=dialog)))

        self.assertIs(await PlaywrightScanner._find_delivery_postal_input(page), visible)

    async def test_already_correct_delivery_input_skips_clear_and_type(self):
        error, _ = await self.check_british_postal_readback(
            "London SW1A1AA", input_value="SW1A1AA", already_correct=True
        )
        self.assertIsNone(error)

    async def test_fallback_does_not_use_navigation_search_while_dialog_is_loading(self):
        from unittest.mock import Mock

        search = Mock(get_attribute=AsyncMock(return_value="search"), is_visible=AsyncMock(return_value=True))
        candidates = Mock(count=AsyncMock(return_value=1), nth=Mock(return_value=search))
        missing = Mock()
        dialog = Mock(last=Mock(count=AsyncMock(return_value=0)))
        page = Mock(locator=Mock(side_effect=[dialog, candidates, missing]))

        self.assertIs(await PlaywrightScanner._find_delivery_postal_input(page), missing)

    async def check_british_postal_readback(
        self, readback, *, input_value="SW1A 1AA", delayed_input=False,
        missing_input=False, already_correct=False,
    ):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock

        page = FakePage()
        scanner = self.build(page)
        scanner._close_delivery_dialog = AsyncMock()
        page.wait_for_timeout = AsyncMock()
        header = Mock(
            count=AsyncMock(return_value=int(readback is not None)),
            wait_for=AsyncMock(side_effect=PlaywrightTimeoutError("header hidden") if readback is None else None),
            is_visible=AsyncMock(return_value=readback is not None),
            inner_text=AsyncMock(return_value=readback),
        )
        control = AsyncMock()
        control.count.return_value = 1
        control.is_visible.return_value = True
        field = AsyncMock()
        field.count.return_value = 0 if delayed_input or missing_input else 1
        field.is_visible.return_value = not missing_input
        field.input_value.side_effect = [input_value] if already_correct else [input_value, input_value]

        async def wait_for_input(*, state, timeout):
            self.assertEqual(state, "visible")
            if missing_input:
                import asyncio

                await asyncio.sleep(1)
            field.count.return_value = 1

        field.wait_for.side_effect = wait_for_input
        scanner._find_delivery_postal_input = AsyncMock(return_value=Mock(
            count=AsyncMock(return_value=0), is_visible=AsyncMock(return_value=False),
        ))
        if missing_input:
            scanner.timeout_ms = 50
        locators = {"#glow-ingress-block": header, "#GLUXZipUpdateInput": field}
        page.locator = lambda selector: Mock(first=locators.get(selector, control))
        with TemporaryDirectory() as directory:
            scanner.delivery_diagnostic_root = Path(directory)
            error = await scanner._configure_delivery(
                page, FakeProfile(), self.delivery_product(country="GB"), "SW1A 1AA", Path(directory)
            )
        if already_correct:
            field.fill.assert_not_awaited()
            field.type.assert_not_awaited()
        if delayed_input:
            field.wait_for.assert_awaited()
        return error, header

    def test_postal_code_ignores_platform_value_from_another_country(self):
        scanner = self.build(FakePage())
        current = self.delivery_product(country="FR")
        self.assertEqual(scanner._resolve_postal_code(current), "75001")

    async def test_missing_or_unsupported_market_stops_before_browser_start(self):
        page = FakePage()
        scanner = self.build(page)
        for country in ("", "XX"):
            with self.subTest(country=country):
                result = await scanner.scan(self.delivery_product(country=country))
                self.assertEqual(result.status, ProductScanStatus.TECHNICAL_FAILURE)
                self.assertEqual(result.error_code, ScanErrorCode.POSTAL_CODE_REQUIRED)
                self.assertIn("站点", result.error_message)
        self.assertFalse(scanner.browser_manager.started)
        self.assertEqual(page.screenshot_calls, 0)

    async def test_non_amazon_does_not_configure_delivery(self):
        from unittest.mock import AsyncMock

        scanner = self.build(FakePage())
        scanner._configure_delivery = AsyncMock()
        result = await scanner.scan(self.delivery_product(platform="ebay"))

        self.assertEqual(result.status, ProductScanStatus.HEALTHY)
        scanner._configure_delivery.assert_not_awaited()

    async def test_delivery_failure_blocks_product_evidence(self):
        from unittest.mock import AsyncMock, Mock

        page = FakePage()
        page.locator = Mock(
            return_value=Mock(
                first=Mock(
                    count=AsyncMock(return_value=0),
                    is_visible=AsyncMock(return_value=False),
                    inner_text=AsyncMock(return_value=""),
                    click=AsyncMock(side_effect=RuntimeError("dialog blocked")),
                )
            )
        )
        scanner = self.build(page)
        profile = FakeProfile()
        profile.cookies = {}
        profile.location = {}
        scanner.platform_registry = Mock()
        scanner.platform_registry.load.return_value = profile

        observation = await scanner.scan(self.delivery_product())

        self.assertEqual(observation.status, ProductScanStatus.TECHNICAL_FAILURE)
        self.assertIsNotNone(observation.error_code)
        self.assertEqual(observation.error_code, "DELIVERY_REGION_UNVERIFIED")
        self.assertIn("delivery", observation.error_message)

    async def test_delivery_timeout_is_reported_and_blocks_product_evidence(self):
        import asyncio
        from unittest.mock import Mock

        page = FakePage()
        scanner = self.build(page, delivery_timeout_ms=50)
        profile = FakeProfile()
        profile.cookies = {}
        profile.location = {}
        scanner.platform_registry = Mock()
        scanner.platform_registry.load.return_value = profile

        async def never_finishes(*args, **kwargs):
            await asyncio.sleep(10)

        scanner._configure_delivery = never_finishes

        observation = await scanner.scan(self.delivery_product())

        self.assertEqual(observation.status, ProductScanStatus.TECHNICAL_FAILURE)
        self.assertIn("timed out", observation.error_message)


if __name__ == "__main__":
    unittest.main()
