import os
import re

import uvicorn
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from .client import PilotClient, failure
from .server import build_server


def build_http_app(base_url: str):
    PilotClient(base_url, "startup-validation")
    app = build_server().streamable_http_app()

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
    base_url = os.environ.get("AI_SPIDER_API_URL", "http://127.0.0.1:8000")
    uvicorn.run(build_http_app(base_url), host="127.0.0.1", port=8011, proxy_headers=False)


if __name__ == "__main__":
    main()
