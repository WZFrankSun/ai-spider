import hmac
import time
from secrets import compare_digest, token_urlsafe
from urllib.parse import urlsplit

from fastapi import Header, Request, Response

from .errors import ErrorCode, api_error
from .responses import ok

SESSION_COOKIE = "monitor_session"
SESSION_TTL_SECONDS = 8 * 3600
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class WriteAuth:
    def __init__(self, api_key: str, allowed_origins: tuple[str, ...]):
        self.api_key = api_key.encode()
        self.allowed_origins = frozenset(allowed_origins)

    def _key_matches(self, supplied: str | None) -> bool:
        return bool(supplied and compare_digest(supplied.encode(), self.api_key))

    def _signature(self, value: str) -> str:
        # 用途前缀避免和同一密钥签发的其他数据混用。
        return hmac.digest(self.api_key, ("monitor-session:" + value).encode(), "sha256").hex()

    def _session_matches(self, token: str) -> bool:
        issued, separator, signed = token.partition(".")
        nonce, separator2, signature = signed.partition(".")
        if not (separator and separator2 and issued.isascii() and issued.isdecimal()):
            return False
        if len(issued) > 12 or not 0 <= time.time() - int(issued) < SESSION_TTL_SECONDS:
            return False
        return compare_digest(signature.encode(), self._signature(f"{issued}.{nonce}").encode())

    def _trusted_origin(self, request: Request) -> bool:
        origin = request.headers.get("origin")
        if origin is None:
            try:
                referer = urlsplit(request.headers.get("referer", ""))
                origin = f"{referer.scheme}://{referer.netloc}"
            except ValueError:
                return False
        return origin in self.allowed_origins

    async def require(
        self, request: Request, x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    ) -> None:
        if not self.api_key or request.method not in WRITE_METHODS:
            return
        if self._key_matches(x_api_key):
            return
        if self._trusted_origin(request) and self._session_matches(request.cookies.get(SESSION_COOKIE, "")):
            return
        raise api_error(401, ErrorCode.UNAUTHORIZED, "缺少或无效的接口密钥")

    async def issue_session(
        self, request: Request, response: Response,
        x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    ):
        response.headers["Cache-Control"] = "no-store"
        if not self.api_key:
            return ok({"authenticated": False})
        # 来源校验只约束浏览器。签发必须另行验证密钥，避免脚本伪造来源获得写权限。
        if not self._key_matches(x_api_key):
            raise api_error(401, ErrorCode.UNAUTHORIZED, "请输入正确的接口密钥")
        if not self._trusted_origin(request):
            raise api_error(403, ErrorCode.UNAUTHORIZED, "请求来源不被允许")
        payload = f"{int(time.time())}.{token_urlsafe(24)}"
        response.set_cookie(
            SESSION_COOKIE, f"{payload}.{self._signature(payload)}",
            httponly=True, samesite="strict", secure=request.url.scheme == "https",
            max_age=SESSION_TTL_SECONDS, path="/api",
        )
        return ok({"authenticated": True, "expires_in": SESSION_TTL_SECONDS})
