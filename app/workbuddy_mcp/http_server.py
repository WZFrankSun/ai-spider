import os
import re
from argparse import ArgumentParser
from ipaddress import IPv4Address

import uvicorn
from mcp.server.transport_security import TransportSecuritySettings
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from .client import PilotClient, failure
from .server import build_server


def build_http_app(base_url: str, *, bind_host: str = "127.0.0.1"):
    PilotClient(base_url, "startup-validation")
    # 只允许当前监听地址，避免局域网试用时关闭 SDK 的主机保护。
    allowed_hosts = [f"{bind_host}:8011"]
    if bind_host == "127.0.0.1":
        allowed_hosts.append("localhost:8011")
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts,
        allowed_origins=[f"http://{host}" for host in allowed_hosts],
    )
    app = build_server(transport_security=security).streamable_http_app()

    async def authenticate(request: Request, call_next):
        if request.url.path != "/mcp":
            return await call_next(request)
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer" and re.fullmatch(r"[a-zA-Z0-9_-]{24,128}", token):
            client = PilotClient(base_url, token)
            # 使用同一个后端判断凭据，避免两套运营名单随配置变动产生差异。
            health = await client.request("GET", "/health")
            if health["success"]:
                request.state.pilot_client = client
                return await call_next(request)
            if health.get("error", {}).get("code") != "UNAUTHORIZED":
                return JSONResponse(failure("UPSTREAM_UNAVAILABLE", "暂时无法访问 AI-Spider 服务"), status_code=503)
        return JSONResponse(
            failure("UNAUTHORIZED", "缺少或无效的试用凭据"),
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )

    app.add_middleware(BaseHTTPMiddleware, dispatch=authenticate)
    return app


def main():
    parser = ArgumentParser(description="启动 AI-Spider 的 Streamable HTTP MCP 入口")
    parser.add_argument("--host", type=IPv4Address, default="127.0.0.1", help="监听的本机 IPv4 地址")
    host = parser.parse_args().host
    if host.is_unspecified:
        parser.error("--host 必须指定一个本机 IPv4 地址")
    base_url = os.environ.get("AI_SPIDER_API_URL", "http://127.0.0.1:8000")
    uvicorn.run(build_http_app(base_url, bind_host=str(host)), host=str(host), port=8011, proxy_headers=False)


if __name__ == "__main__":
    main()
