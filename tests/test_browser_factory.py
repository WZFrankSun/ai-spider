import unittest
from unittest.mock import AsyncMock, patch

from app.browser.browser_factory import BrowserFactory


class BrowserFactoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_optional_launch_settings_and_defaults(self):
        with patch("app.browser.browser_factory.async_playwright") as driver:
            playwright = AsyncMock()
            driver.return_value.start = AsyncMock(return_value=playwright)
            await BrowserFactory.create()
            playwright.chromium.launch.assert_awaited_once_with(headless=True)
            playwright.chromium.launch.reset_mock()
            await BrowserFactory.create(
                headless=False, executable_path="/opt/browser", channel="chrome",
                args=("--lang=de", "--disable-gpu"),
            )
            playwright.chromium.launch.assert_awaited_once_with(
                headless=False, executable_path="/opt/browser", channel="chrome",
                args=["--lang=de", "--disable-gpu"],
            )
