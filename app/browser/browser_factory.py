from pathlib import Path

from playwright.async_api import async_playwright


class BrowserFactory:

    '''
        浏览器工厂类
    '''

    @staticmethod
    async def create(
        headless: bool = True, *, executable_path: str | Path | None = None,
        channel: str = "", args: tuple[str, ...] = (),
    ):
        playwright = await async_playwright().start()
        options = {"headless": headless}
        if executable_path:
            options["executable_path"] = executable_path
        if channel:
            options["channel"] = channel
        if args:
            options["args"] = list(args)
        try:
            browser = await playwright.chromium.launch(**options)
        except BaseException:
            # 启动失败或取消时也应回收已经启动的 Playwright 驱动。
            await playwright.stop()
            raise
        return playwright, browser
