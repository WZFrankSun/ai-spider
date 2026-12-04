import asyncio
import os
import sys
from time import monotonic
from typing import Any, Literal

from mcp.server.fastmcp import Context, FastMCP, Image
from mcp.server.transport_security import TransportSecuritySettings

from .client import PilotClient, failure, segment


def build_server(
    client: PilotClient | None = None, *, transport_security: TransportSecuritySettings | None = None,
) -> FastMCP:
    mcp = FastMCP(
        "AI-Spider", stateless_http=True, json_response=True, transport_security=transport_security,
    )

    def upstream(ctx: Context) -> PilotClient:
        # HTTP 凭据只在当前请求内流转，避免并发调用共享运营身份。
        return client if client is not None else ctx.request_context.request.state.pilot_client

    @mcp.tool()
    async def find_products(ctx: Context, country: str = "", sku: str = "") -> dict[str, Any]:
        """查询可扫描商品。选择商品时使用返回的 ID，SKU 可能跨站或跨店重复。"""
        return await upstream(ctx).request("GET", "/products", params={"country": country, "sku": sku})

    @mcp.tool()
    async def preview_product_entry(ctx: Context, country: str, store_code: str, sku: str, name: str, url: str) -> dict[str, Any]:
        """预览 Amazon 商品录入，向操作者展示字段并等待明确确认。"""
        return await upstream(ctx).request("POST", "/products/preview", json={
            "platform": "amazon", "country": country.upper(), "store_code": store_code,
            "sku": sku, "name": name, "url": url,
        })

    @mcp.tool()
    async def preview_scan_batch(ctx: Context, country: str, product_ids: list[str] | None = None) -> dict[str, Any]:
        """预览扫描范围。未传商品 ID 表示本站全量，仅在用户明确指定全量时省略。"""
        return await upstream(ctx).request("POST", "/batches/preview",
                                    json={"country": country.upper(), "product_ids": product_ids})

    @mcp.tool()
    async def confirm_preview(ctx: Context, preview_id: str) -> dict[str, Any]:
        """用户明确确认后，提交该预览。扫描返回固定的任务 ID。写入超时不得自动重发。"""
        return await upstream(ctx).request("POST", "/confirm", json={"preview_id": preview_id})

    @mcp.tool()
    async def get_scan_status(ctx: Context, task_id: str | None = None) -> dict[str, Any]:
        """查询本人批次进度。丢失确认响应时省略任务 ID，先找最近提交记录。"""
        return await upstream(ctx).request("GET", "/batches" if task_id is None else "/batches/" + segment(task_id))

    @mcp.tool()
    async def wait_for_scan_result(ctx: Context, task_id: str, wait_seconds: int = 20) -> dict[str, Any]:
        """有限时长等待已提交的批次。未完成时返回原任务 ID，继续查询同一批。"""
        deadline = monotonic() + min(30, max(1, wait_seconds))
        latest = None
        try:
            async with asyncio.timeout_at(asyncio.get_running_loop().time() + min(30, max(1, wait_seconds))):
                while True:
                    latest = await get_scan_status(ctx, task_id)
                    if not latest["success"] or latest["data"]["status"] in ("finished", "failed"):
                        return latest
                    await asyncio.sleep(min(2, max(0, deadline - monotonic())))
        except TimeoutError:
            return latest or failure("WAIT_TIMEOUT", "等待已达上限，请用原任务 ID 继续查询")

    @mcp.tool()
    async def list_inventory_alerts(ctx: Context, country: str = "", sku: str = "") -> dict[str, Any]:
        """查询活动库存告警，可按站点或 SKU 缩小范围。"""
        return await upstream(ctx).request("GET", "/alerts", params={"country": country, "sku": sku})

    @mcp.tool(structured_output=False)
    async def get_scan_evidence(ctx: Context, task_id: str, scan_id: str, kind: Literal["full", "roi"] = "full") -> Image | str:
        """按需读取本人批次的异常截图，图片过大、已清理或无权限时返回说明。"""
        data = await upstream(ctx).image(f"/batches/{segment(task_id)}/evidence/{segment(scan_id)}/{kind}")
        return Image(data=data, format="png") if data else "截图不可用，请核对扫描编号与批次归属。"

    return mcp


def main():
    try:
        client = PilotClient(os.environ.get("AI_SPIDER_API_URL", ""), os.environ.get("AI_SPIDER_TOKEN", ""))
    except ValueError:
        print("AI-Spider MCP requires a valid service address and trial credential.", file=sys.stderr)
        raise SystemExit(2) from None
    build_server(client).run(transport="stdio")


if __name__ == "__main__":
    main()
