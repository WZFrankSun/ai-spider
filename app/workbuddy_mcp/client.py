import re
from urllib.parse import urlsplit

import httpx


MAX_IMAGE_BYTES = 4 * 1024 * 1024


def failure(code, message):
    return {"success": False, "error": {"code": code, "message": message}}


def segment(value: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,160}", value):
        raise ValueError("ID 格式无效")
    return value


class PilotClient:
    def __init__(self, base_url: str, token: str, *, http: httpx.AsyncClient | None = None):
        parsed = urlsplit(base_url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment or not token):
            raise ValueError("WorkBuddy pilot URL or credential is missing or invalid")
        self.base = base_url.rstrip("/") + "/api/workbuddy/v1"
        self.headers = {"Authorization": "Bearer " + token}
        self.external_client = http

    async def request(self, method: str, path: str, **kwargs):
        try:
            if self.external_client:
                response = await self.external_client.request(method, self.base + path, headers=self.headers, **kwargs)
            else:
                async with httpx.AsyncClient(timeout=10, trust_env=False, follow_redirects=False) as http:
                    response = await http.request(method, self.base + path, headers=self.headers, **kwargs)
            payload = response.json()
            if isinstance(payload, dict) and type(payload.get("success")) is bool:
                return payload
        except httpx.RequestError:
            if method == "POST" and path == "/confirm":
                return failure("WRITE_OUTCOME_UNKNOWN", "请求结果未知，先查询已有商品或批次，勿自动重发")
            return failure("UPSTREAM_UNAVAILABLE", "暂时无法访问 AI-Spider 服务")
        except ValueError:
            pass
        return failure("UPSTREAM_RESPONSE_INVALID", "AI-Spider 返回的结果无法识别，请核对服务地址与版本")

    async def image(self, path: str):
        try:
            async with httpx.AsyncClient(timeout=10, trust_env=False, follow_redirects=False) as http:
                async with http.stream("GET", self.base + path, headers=self.headers) as response:
                    if response.status_code != 200 or response.headers.get("content-type", "").split(";")[0] != "image/png":
                        return None
                    content = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        if len(content) + len(chunk) > MAX_IMAGE_BYTES:
                            return None
                        content.extend(chunk)
                    return bytes(content) if content.startswith(b"\x89PNG\r\n\x1a\n") else None
        except httpx.RequestError:
            return None
