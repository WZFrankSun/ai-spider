import asyncio
import importlib.util
import sys
import unittest


@unittest.skipUnless(importlib.util.find_spec("mcp"), "Install the workbuddy extra")
class WorkBuddyMcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_rejects_missing_credentials(self):
        import httpx

        from app.workbuddy_mcp.http_server import build_http_app

        app = build_http_app("http://127.0.0.1:8000")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8011",
        ) as client:
            response = await client.post("/mcp", json={})
        self.assertEqual(response.status_code, 401)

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

    async def test_http_establishes_mcp_and_uses_request_credentials(self):
        import httpx
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        from unittest.mock import patch

        from app.workbuddy_mcp.client import PilotClient, failure
        from app.workbuddy_mcp.http_server import build_http_app

        token = "local-fixture-credential-123"
        app = build_http_app("http://127.0.0.1:8000", bind_host="192.168.1.213")
        calls = []

        async def upstream(client, method, path, **kwargs):
            if client.headers["Authorization"] != "Bearer " + token:
                return failure("UNAUTHORIZED", "fixture")
            calls.append((method, path, kwargs))
            return {"success": True, "data": {"operator_id": "pilot"}}

        async with asyncio.timeout(10), app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://192.168.1.213:8011",
                headers={"Authorization": "Bearer " + token},
            ) as http:
                with patch.object(PilotClient, "request", upstream):
                    rejected = await http.post("/mcp", headers={"Authorization": "Bearer " + "x" * 24}, json={})
                    self.assertEqual(rejected.status_code, 401)
                    wrong_host = await http.post("/mcp", headers={"Host": "unexpected.example:8011"}, json={})
                    self.assertEqual(wrong_host.status_code, 421)
                    async with streamable_http_client("http://192.168.1.213:8011/mcp", http_client=http) as (read, write, _):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            tools = (await session.list_tools()).tools
                            self.assertEqual(len(tools), 8)
                            result = await session.call_tool("find_products", {"country": "DE", "sku": "local-sku"})
                            self.assertFalse(result.isError)
                            self.assertEqual(result.structuredContent["data"]["operator_id"], "pilot")
        self.assertIn(("GET", "/products", {"params": {"country": "DE", "sku": "local-sku"}}), calls)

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
