from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from app.monitoring.application.scan_batches import ScanBatchRunningError
from app.monitoring.application.workbuddy_previews import PreviewNotFound, PreviewStore
from app.monitoring.domain.policies import supports_live_scan

from .errors import ErrorCode, api_error
from .responses import ApiResponse, ok
from .schemas import ProductEntryFields, ProductEntryRequest
from .workbuddy_auth import PREFIX, PilotAccess, PilotOperator


class PilotProduct(BaseModel):
    id: str
    country: str
    sku: str
    name: str
    store_code: str
    status: str


class PilotAlert(BaseModel):
    id: str
    country: str
    sku: str
    status: str


class PilotException(BaseModel):
    product_id: str
    sku: str | None
    status: str
    error_code: str | None
    alert_status: str | None
    scan_id: str | None


class PilotBatch(BaseModel):
    task_id: str
    status: str
    total: int
    finished_count: int
    healthy: int
    inventory_risk: int
    technical_failure: int
    finished_at: datetime | None
    error_code: str | None
    exceptions: list[PilotException]


class ScanPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    country: str = Field(min_length=2, max_length=2)
    product_ids: list[str] | None = Field(default=None, min_length=1, max_length=500)


class ConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class PilotPreview(BaseModel):
    preview_id: str
    kind: Literal["product", "scan"]
    details: dict
    expires_in: int


class PilotConfirmation(BaseModel):
    product_id: str | None = None
    task_id: str | None = None
    status: str | None = None
    total: int | None = None


class RecentPilotBatch(BaseModel):
    task_id: str
    status: str
    total: int
    submitted_at: datetime
    product_ids: list[str]


def build_pilot_router(state, access: PilotAccess, screenshot, create_product, product_mutations):
    router = APIRouter(prefix=PREFIX)
    auth = Depends(access.require)
    previews = PreviewStore()

    async def offer(operator, kind, details):
        try:
            preview = await previews.create(operator.id, kind, details)
        except OverflowError as exc:
            raise api_error(409, ErrorCode.CONFLICT, "预览过多，请稍后重试") from exc
        return ok(PilotPreview(preview_id=preview.id, kind=kind, details=details, expires_in=previews.ttl_seconds))

    async def station_products(country):
        return {product.id: product for product in await state.products.list_enabled()
                if product.country == country and supports_live_scan(product)}

    async def owned(task_id, operator):
        result = await state.scan_batches.get(task_id, item_limit=None)
        if not result or result[0].requested_by != operator.requested_by:
            raise api_error(404, ErrorCode.SCAN_BATCH_NOT_FOUND, "未找到扫描批次")
        return result

    @router.get("/health", response_model=ApiResponse[dict[str, str]])
    async def health(operator: PilotOperator = auth):
        return ok({"operator_id": operator.id})

    @router.post("/products/preview", response_model=ApiResponse[PilotPreview])
    async def preview_product(body: ProductEntryFields, operator: PilotOperator = auth):
        if state.mode != "real":
            raise api_error(404, ErrorCode.PRODUCT_MODE_UNAVAILABLE, "商品录入仅在真实模式可用")
        return await offer(operator, "product", {**body.model_dump(), "added_by": operator.added_by})

    @router.post("/batches/preview", response_model=ApiResponse[PilotPreview])
    async def preview_batch(body: ScanPreviewRequest, operator: PilotOperator = auth):
        country = body.country.upper()
        available = await station_products(country)
        # 只有省略清单才表示全站，空清单直接拒绝以免零选择被误作全量。
        ids = sorted(available) if body.product_ids is None else body.product_ids
        if not ids or len(set(ids)) != len(ids) or set(ids) - available.keys():
            raise api_error(400, ErrorCode.VALIDATION_ERROR, "商品清单为空、重复或含本站不可扫描商品")
        return await offer(operator, "scan", {"country": country, "product_ids": ids, "total": len(ids),
                                               "scope": "station" if body.product_ids is None else "selected"})

    @router.post("/confirm", response_model=ApiResponse[PilotConfirmation])
    async def confirm(body: ConfirmRequest, operator: PilotOperator = auth):
        async def submit(preview):
            if preview.kind == "product":
                result = await create_product(ProductEntryRequest(**preview.details))
                return {"product_id": result.data["id"]}
            details = preview.details
            ids = set(details["product_ids"])
            # 网页录入和删除也持有同一把锁，范围复核到提交之间不会发生商品变更。
            async with product_mutations:
                available = await station_products(details["country"])
                if ids - available.keys() or (details["scope"] == "station" and ids != available.keys()):
                    raise api_error(409, ErrorCode.CONFLICT, "扫描范围已变化，请重新预览并确认")
                try:
                    batch = await state.scan_batches.start(product_ids=details["product_ids"],
                                                           requested_by=operator.requested_by, enqueue_if_busy=True)
                except ScanBatchRunningError as exc:
                    raise api_error(409, ErrorCode.SCAN_BATCH_RUNNING, str(exc), product_ids=exc.product_ids) from exc
                except ValueError as exc:
                    raise api_error(409, ErrorCode.CONFLICT, "扫描范围已变化，请重新预览并确认") from exc
            return {"task_id": batch.id, "status": batch.status, "total": batch.total}

        try:
            return ok(await previews.confirm(body.preview_id, operator.id, submit))
        except PreviewNotFound as exc:
            raise api_error(404, ErrorCode.NOT_FOUND, "预览不存在或已过期") from exc

    @router.get("/products", response_model=ApiResponse[list[PilotProduct]])
    async def products(country: str = "", sku: str = "", limit: int = Query(100, ge=1, le=500),
                       operator: PilotOperator = auth):
        rows = [p for p in await state.products.list_enabled()
                if supports_live_scan(p) and (not country or p.country == country.upper())
                and (not sku or p.sku.casefold() == sku.casefold())]
        return ok([PilotProduct.model_validate(p, from_attributes=True) for p in rows[:limit]])

    @router.get("/alerts", response_model=ApiResponse[list[PilotAlert]])
    async def alerts(country: str = "", sku: str = "", limit: int = Query(100, ge=1, le=200),
                     operator: PilotOperator = auth):
        products_by_id = {p.id: p for p in await state.products.list_enabled()}
        result = []
        for alert in await state.alerts.list_all():
            product = products_by_id.get(alert.product_id)
            if (product and alert.status.value not in {"resolved", "dismissed"}
                    and (not country or product.country == country.upper())
                    and (not sku or product.sku.casefold() == sku.casefold())):
                result.append(PilotAlert(id=alert.id, country=product.country, sku=product.sku, status=alert.status))
        return ok(result[:limit])

    @router.get("/batches", response_model=ApiResponse[list[RecentPilotBatch]])
    async def recent_batches(operator: PilotOperator = auth):
        rows = await state.scan_batches.recent_for(operator.requested_by)
        return ok([RecentPilotBatch(task_id=row.id, status=row.status, total=row.total,
                                    submitted_at=row.queued_at or row.started_at,
                                    product_ids=row.requested_product_ids or []) for row in rows])

    @router.get("/batches/{task_id}", response_model=ApiResponse[PilotBatch])
    async def batch(task_id: str, operator: PilotOperator = auth):
        row, items = await owned(task_id, operator)
        by_id = {p.id: p for p in await state.products.list_all()}
        alerts = {a.product_id: a.status.value for a in await state.alerts.list_all()
                  if a.status.value not in {"resolved", "dismissed"}} if row.inventory_risk else {}
        exceptions = [PilotException(product_id=item.product_id, sku=getattr(by_id.get(item.product_id), "sku", None),
                                     status=item.status, error_code=item.error_code, scan_id=item.scan_id,
                                     alert_status=alerts.get(item.product_id) if item.status.value == "inventory_risk" else None)
                      for item in items if item.status.value != "healthy"]
        counts = {name: getattr(row, name) for name in (
            "status", "total", "finished_count", "healthy", "inventory_risk", "technical_failure",
            "finished_at", "error_code",
        )}
        return ok(PilotBatch(task_id=row.id, exceptions=exceptions, **counts))

    @router.get("/batches/{task_id}/evidence/{scan_id}/{kind}")
    async def evidence(task_id: str, scan_id: str, kind: Literal["full", "roi"], operator: PilotOperator = auth):
        _, items = await owned(task_id, operator)
        if not any(item.scan_id == scan_id and item.status.value != "healthy" for item in items):
            raise api_error(404, ErrorCode.ARTIFACT_NOT_FOUND, "未找到该批次的异常证据")
        return await screenshot(scan_id, kind)

    return router
