import logging
from enum import StrEnum
from http import HTTPStatus

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


class ErrorCode(StrEnum):
    INTERNAL_ERROR = "INTERNAL_ERROR"
    NOT_FOUND = "NOT_FOUND"
    CONFLICT = "CONFLICT"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    PRODUCT_NOT_FOUND = "PRODUCT_NOT_FOUND"
    PRODUCT_DISABLED = "PRODUCT_DISABLED"
    PRODUCT_DUPLICATED = "PRODUCT_DUPLICATED"
    PRODUCT_UNSUPPORTED_PLATFORM = "PRODUCT_UNSUPPORTED_PLATFORM"
    PRODUCT_MODE_UNAVAILABLE = "PRODUCT_MODE_UNAVAILABLE"
    SCAN_IN_PROGRESS = "SCAN_IN_PROGRESS"
    SCAN_NOT_FOUND = "SCAN_NOT_FOUND"
    SCAN_BATCH_NOT_FOUND = "SCAN_BATCH_NOT_FOUND"
    SCAN_BATCH_RUNNING = "SCAN_BATCH_RUNNING"
    ALERT_NOT_FOUND = "ALERT_NOT_FOUND"
    ARTIFACT_NOT_FOUND = "ARTIFACT_NOT_FOUND"
    ARTIFACT_DELETE_FAILED = "ARTIFACT_DELETE_FAILED"
    UNAUTHORIZED = "UNAUTHORIZED"


def api_error(status: int, code: ErrorCode, message: str, **details) -> HTTPException:
    return HTTPException(status, {"code": code.value, "message": message, "details": details})


def register_exception_handlers(app: FastAPI) -> None:
    from .responses import ErrorResponse

    def respond(status, code, message, details=None, headers=None):
        body = ErrorResponse(error={"code": code, "message": message, "details": details or {}})
        return JSONResponse(body.model_dump(mode="json"), status_code=status, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation(request: Request, exc: RequestValidationError):
        # 仅回传字段位置和提示，避免把请求内容反射给调用方。
        fields = [{key: entry[key] for key in ("loc", "msg", "type")} for entry in exc.errors()]
        message = fields[0]["msg"].removeprefix("Value error, ") if fields else "请求参数不合法"
        code = (
            ErrorCode.PRODUCT_UNSUPPORTED_PLATFORM
            if fields and fields[0]["type"] == "product_unsupported_platform"
            else ErrorCode.VALIDATION_ERROR
        )
        return respond(422, code, message, {"fields": fields})

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        default = {
            400: ErrorCode.VALIDATION_ERROR,
            401: ErrorCode.UNAUTHORIZED,
            404: ErrorCode.NOT_FOUND,
            405: ErrorCode.METHOD_NOT_ALLOWED,
            409: ErrorCode.CONFLICT,
            422: ErrorCode.VALIDATION_ERROR,
        }.get(exc.status_code, ErrorCode.INTERNAL_ERROR)
        detail = exc.detail if isinstance(exc.detail, dict) else {"message": exc.detail}
        try:
            code = ErrorCode(detail.get("code"))
        except ValueError:
            code = default
        details = dict(detail.get("details") or {})
        if "product_id" in detail:
            details["product_id"] = detail["product_id"]
        message = detail.get("message") or HTTPStatus(exc.status_code).phrase
        return respond(exc.status_code, code, message, details, exc.headers)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        logger.error("Unhandled API error: %s %s", request.method, request.url.path, exc_info=exc)
        return respond(500, ErrorCode.INTERNAL_ERROR, "服务内部错误")
