import asyncio
import importlib.util
import sys
import unittest


@unittest.skipUnless(importlib.util.find_spec("mcp"), "Install the workbuddy extra")
class WorkBuddyMcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_sdk_discovers_expected_stdio_tools(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(command=sys.executable, args=["-m", "app.workbuddy_mcp.server"],
                                       env={"AI_SPIDER_API_URL": "http://127.0.0.1:8010",
                                            "AI_SPIDER_TOKEN": "fixture-only"})
        async with asyncio.timeout(15), stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                names = {tool.name for tool in tools}
                self.assertIsNotNone(next(tool for tool in tools if tool.name == "find_products").outputSchema)
        self.assertEqual(names, {"find_products", "preview_product_entry", "preview_scan_batch", "confirm_preview",
                                 "get_scan_status", "wait_for_scan_result", "list_inventory_alerts", "get_scan_evidence"})

    async def test_client_preserves_conflict_and_does_not_repeat_write_timeout(self):
        import httpx

        from app.workbuddy_mcp.client import PilotClient

        calls = []

        def responder(request):
            calls.append(request)
            if request.url.path.endswith("/confirm"):
                raise httpx.ReadTimeout("fixture")
            return httpx.Response(409, json={"success": False, "error": {"code": "SCAN_BATCH_RUNNING",
                                  "message": "重复商品", "details": {"product_ids": ["one"]}}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(responder)) as http:
            client = PilotClient("http://127.0.0.1:8010", "fixture", http=http)
            conflicted = await client.request("GET", "/batches/one")
            timed_out = await client.request("POST", "/confirm", json={"preview_id": "id"})
        self.assertEqual(conflicted["error"]["details"]["product_ids"], ["one"])
        self.assertEqual(timed_out["error"]["code"], "WRITE_OUTCOME_UNKNOWN")
        self.assertEqual(len(calls), 2)
