from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from html import escape
import re
import json
from pathlib import Path
from uuid import uuid4
from typing import Any, Callable, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from app.monitoring.adapters.demo_scanner import DemoScanner
from app.monitoring.adapters.memory_repositories import (
    MemoryAlertRepository,
    MemoryProductRepository,
    MemoryScanBatchRepository,
    MemoryScanRepository,
)
from app.monitoring.application.scan_product import ScanCoordinator, ScanInProgressError, ScanProduct
from app.monitoring.application.scan_batches import ScanBatchRunningError, ScanBatches
from app.monitoring.application.evidence_links import evidence_path
from app.monitoring.application.scheduled_scan import HourlyScanRunner
from app.monitoring.application.archive_alerts import ArchiveAlerts
from app.monitoring.application.artifact_cleanup import ArtifactCleanup
from app.monitoring.application.dismiss_alert import DismissAlert, DismissRequest
from app.monitoring.application.verify_alert import VerifyAlert
from app.monitoring.domain.models import (
    Alert,
    Product,
    ProductScanStatus,
    Scan,
)
from app.monitoring.runtime_config import MonitoringRuntimeConfig, load_monitoring_config, monitoring_status

from .errors import ErrorCode, api_error, register_exception_handlers
from .responses import (
    AlertResponse, ApiResponse, ErrorResponse, MonitoredProductResponse, ProductResponse, ScanBatchAccepted,
    ScanBatchResponse, ScanQueueItem, ScanResponse, ScanResultResponse, ok,
)
from .schemas import DemoResultRequest, ProductBatchDeleteRequest, ProductEntryRequest, ScanBatchRequest, amazon_asin
from .security import WriteAuth
from .workbuddy_auth import PREFIX, PilotAccess
from .workbuddy_routes import build_pilot_router
from app.monitoring.application.ports import AlertRepository, DuplicateProductError, ProductRepository, ScanRepository
from app.monitoring.domain.policies import supports_live_scan
from app.monitoring.config.markets import ENTRY_COUNTRIES, resolve_target_postal_code
from app.monitoring.config.platform_capabilities import PLATFORM_CAPABILITIES


@dataclass
class MonitoringContainer:
    products: ProductRepository
    scans: ScanRepository
    alerts: AlertRepository
    scanner: Any
    scan_product: ScanProduct
    verify_alert: VerifyAlert
    dismiss_alert: DismissAlert
    demo_auto_recover: bool = False
    mode: str = "demo"
    scheduler_enabled: bool = False
    scheduler_running: bool = False
    artifact_cleanup: ArtifactCleanup | None = None
    scan_batches: ScanBatches | None = None

    @classmethod
    def demo(cls) -> "MonitoringContainer":
        products = MemoryProductRepository(_demo_products())
        scanner = DemoScanner(awaitable_products(products))
        return cls.from_dependencies(
            products=products,
            scanner=scanner,
            mode="demo",
        )

    @classmethod
    def from_dependencies(
        cls,
        products: ProductRepository,
        scanner: Any,
        *,
        scans: ScanRepository | None = None,
        alerts: AlertRepository | None = None,
        mode: str = "real",
        demo_auto_recover: bool = False,
        max_concurrency: int = 3,
    ) -> "MonitoringContainer":
        scans = scans or MemoryScanRepository()
        alerts = alerts or MemoryAlertRepository()
        coordinator = ScanCoordinator(max_concurrency)
        return cls(
            products=products,
            scans=scans,
            alerts=alerts,
            scanner=scanner,
            scan_product=ScanProduct(products, scans, alerts, scanner, coordinator),
            verify_alert=VerifyAlert(products, scans, alerts, scanner, coordinator),
            dismiss_alert=DismissAlert(alerts),
            demo_auto_recover=demo_auto_recover,
            mode=mode,
        )


def create_monitoring_app(
    container: MonitoringContainer | None = None,
    *,
    demo_auto_recover: bool = False,
    lifespan: Callable | None = None,
    monitoring_config: MonitoringRuntimeConfig | None = None,
) -> FastAPI:
    state = container or MonitoringContainer.demo()
    state.demo_auto_recover = state.demo_auto_recover or demo_auto_recover
    runtime_config = monitoring_config or MonitoringRuntimeConfig(mode=state.mode)
    if state.scan_batches is None:
        state.scan_batches = ScanBatches(MemoryScanBatchRepository(), HourlyScanRunner(
            state.products, state.scan_product, live_only=True,
            max_concurrency=runtime_config.max_concurrency,
            per_product_timeout_seconds=runtime_config.scan_timeout_seconds,
        ))
    batches = state.scan_batches

    @asynccontextmanager
    async def local_lifespan(_app):
        await batches.recover_interrupted()
        await batches.resume_pending()
        try:
            yield
        finally:
            await batches.stop()

    auth = WriteAuth(runtime_config.api_key, runtime_config.allowed_origins)
    pilot = (PilotAccess(runtime_config.workbuddy_operators, runtime_config.workbuddy_allowed_ips)
             if runtime_config.workbuddy_enabled else None)
    product_mutations = asyncio.Lock()

    async def require_write_auth(request: Request):
        # 试用端点通过自己的每用户认证；其他写接口仍使用原有浏览器认证。
        if pilot is None or not request.url.path.startswith(PREFIX + "/"):
            await auth.require(request, request.headers.get("X-API-Key"))

    app = FastAPI(title="Cart Monitor MVP", version="0.2.0", lifespan=lifespan or local_lifespan,
                  dependencies=[Depends(require_write_auth)],
                  responses={code: {"model": ErrorResponse} for code in (400, 401, 404, 409, 422, 500)})
    register_exception_handlers(app)
    app.post("/api/session", response_model=ApiResponse[dict])(auth.issue_session)

    @app.post("/api/scan-runs", status_code=202, response_model=ApiResponse[ScanBatchAccepted])
    async def start_scan_batch(request: ScanBatchRequest | None = None) -> ApiResponse:
        request = request or ScanBatchRequest()
        try:
            batch = await batches.start(product_ids=request.product_ids, requested_by=request.requested_by,
                                        enqueue_if_busy=request.enqueue_if_busy)
        except ScanBatchRunningError as error:
            raise api_error(409, ErrorCode.SCAN_BATCH_RUNNING, str(error)) from error
        except ValueError as error:
            raise api_error(400, ErrorCode.VALIDATION_ERROR, str(error)) from error
        return ok(ScanBatchAccepted(task_id=batch.id, status=batch.status, total=batch.total))

    @app.get("/api/scan-runs", response_model=ApiResponse[str | None])
    async def running_scan_batch() -> ApiResponse:
        return ok(await batches.running_id())

    @app.get("/api/scan-runs/queue", response_model=ApiResponse[list[ScanQueueItem]])
    async def scan_queue() -> ApiResponse:
        active = await batches.active_batches()
        if not active:
            return ok([])
        countries = {product.id: product.country for product in await state.products.list_all()}
        queue = []
        position = 0
        for batch in active:
            if batch.status == "queued":
                position += 1
            markets = {countries.get(id) for id in (batch.requested_product_ids or ())}
            queue.append(ScanQueueItem(
                task_id=batch.id, status=batch.status, total=batch.total, finished_count=batch.finished_count,
                country=next(iter(markets)) if len(markets) == 1 else None,
                queue_position=position if batch.status == "queued" else None, queued_at=batch.queued_at,
            ))
        return ok(queue)

    @app.get("/api/scan-runs/{task_id}", response_model=ApiResponse[ScanBatchResponse])
    async def get_scan_batch(
        task_id: str, include_items: Literal["all", "false"] | None = None,
    ) -> ApiResponse:
        limit = {"all": None, "false": 0}.get(include_items, 200)
        result = await batches.get(task_id, item_limit=limit)
        if result is None:
            raise api_error(404, ErrorCode.SCAN_BATCH_NOT_FOUND, "未找到扫描批次")
        batch, items = result
        return ok(ScanBatchResponse(task_id=batch.id, items=items, **asdict(batch)))

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        template = Path(__file__).resolve().parents[1] / "templates" / "index.html"
        platform_options = "".join(
            f'<option value="{escape(key)}">{escape(capability.name)}</option>'
            for key, capability in PLATFORM_CAPABILITIES.items() if capability.scannable
        )
        html = (template.read_text(encoding="utf-8")
                .replace("__ENTRY_COUNTRIES__", json.dumps(ENTRY_COUNTRIES))
                .replace("__ENTRY_PLATFORM_OPTIONS__", platform_options))
        return re.sub(
            r"(?:<!--|/\*) demo:start (?:-->|\*/)(.*?)(?:<!--|/\*) demo:end (?:-->|\*/)",
            lambda block: block[1] if state.mode == "demo" else "",
            html,
            flags=re.DOTALL,
        )

    @app.get("/api/health", response_model=ApiResponse[Any])
    def health() -> ApiResponse:
        payload = {
            "status": "ok",
            "mode": state.mode,
        }
        if state.mode == "real":
            payload.update(
                scheduler_enabled=state.scheduler_enabled,
                scheduler_running=state.scheduler_running,
            )
        return ok(payload)

    @app.get("/api/monitoring/status", response_model=ApiResponse[Any])
    def monitoring_runtime_status() -> ApiResponse:
        return ok(monitoring_status(runtime_config, scheduler_running=state.scheduler_running))

    async def scan_rows(history: list[Scan]) -> list[dict]:
        root = runtime_config.artifact_root.resolve()
        paths = {
            (scan.id, kind): _screenshot_path(root, getattr(scan.observation, f"{kind}_screenshot_path"))
            for scan in history for kind in ("full", "roi")
        }
        names = {path.name.lower() for path in paths.values() if path}
        records = await state.artifact_cleanup.artifacts.for_filenames(names) if state.artifact_cleanup and names else []
        indexed = defaultdict(list)
        for record in records:
            indexed[_screenshot_path(root, record.path)].append(record)
        linked_names = {path.name.lower() for path in indexed if path}
        references = Counter(
            _screenshot_path(root, raw) for raw in await state.scans.screenshot_paths(linked_names)
        ) if linked_names else {}
        rows = []
        for scan in history:
            row = _scan_json(scan)
            for kind in ("full", "roi"):
                path = paths[scan.id, kind]
                group = indexed.get(path, [])
                if not path or not path.is_file() or any(record.deleted_at for record in group):
                    row["screenshots"][f"{kind}_url"] = None
                elif len(group) == 1 and references.get(path) == 1:
                    record = group[0]
                    if record.product_id == scan.product_id and record.artifact_type == kind:
                        row["screenshots"][f"{kind}_artifact_id"] = record.artifact_id
            rows.append(row)
        return rows

    @app.get("/api/products", response_model=ApiResponse[list[MonitoredProductResponse]])
    async def products() -> ApiResponse:
        enabled = await state.products.list_enabled()
        ids = [product.id for product in enabled]
        latest = await state.scans.latest_for_products(ids)
        reliable = await state.scans.latest_for_products(ids, reliable_only=True)
        latest_rows = {row["product_id"]: row for row in await scan_rows(list(latest.values()))}
        products = []
        for product in enabled:
            payload = _product_json(product, demo=state.mode == "demo")
            if state.scan_product.coordinator.is_active(product.id):
                payload["status"] = "scanning"
            elif payload["status"] == "scanning":
                payload["status"] = "technical_failure"
            elif product.id in latest:
                payload["status"] = latest[product.id].status.value
            payload["latest_scan"] = latest_rows.get(product.id)
            confirmed = reliable.get(product.id)
            payload["latest_reliable_scan"] = {
                "scan_id": confirmed.id, "status": confirmed.status.value, "finished_at": _utc_iso(confirmed.finished_at),
            } if confirmed else None
            products.append(payload)
        return ok(products)

    @app.get("/api/products/manage", response_model=ApiResponse[list[ProductResponse]])
    async def manage_products() -> ApiResponse:
        if state.mode != "real":
            raise api_error(404, ErrorCode.PRODUCT_MODE_UNAVAILABLE, "商品管理仅在真实模式可用")
        return ok([_product_json(product) for product in await state.products.list_all()])

    @app.post("/api/products/batch-delete", response_model=ApiResponse[Any])
    async def delete_products(request: ProductBatchDeleteRequest) -> ApiResponse:
        async with product_mutations:
            return await delete_product_records(request)

    async def delete_product_records(request: ProductBatchDeleteRequest) -> ApiResponse:
        if state.mode != "real":
            raise api_error(404, ErrorCode.PRODUCT_MODE_UNAVAILABLE, "商品管理仅在真实模式可用")
        coordinator = state.scan_product.coordinator
        locked = []
        try:
            for product_id in request.product_ids:
                coordinator.acquire(product_id)
                locked.append(product_id)
            await state.products.delete_many(request.product_ids)
        except ScanInProgressError as exc:
            raise api_error(409, ErrorCode.SCAN_IN_PROGRESS, "选中的商品正在扫描或复查，请等待结束后重试") from exc
        except KeyError as exc:
            raise api_error(409, ErrorCode.PRODUCT_NOT_FOUND, "选中的商品已不存在，请刷新列表后重试") from exc
        finally:
            for product_id in locked:
                coordinator.release(product_id)
        return ok({"deleted_count": len(request.product_ids)})

    @app.post("/api/products", status_code=201, response_model=ApiResponse[ProductResponse])
    async def create_product(request: ProductEntryRequest) -> ApiResponse:
        async with product_mutations:
            return await create_product_record(request)

    async def create_product_record(request: ProductEntryRequest) -> ApiResponse:
        if state.mode != "real":
            raise api_error(404, ErrorCode.PRODUCT_MODE_UNAVAILABLE, "商品录入仅在真实模式可用")
        product = Product(
            id=uuid4().hex,
            page_type="product_detail",
            roi_profile_id=(
                f"amazon_product_detail_{request.country.lower()}_buy_box"
                if request.platform == "amazon" else ""
            ),
            **request.model_dump(),
        )
        try:
            await state.products.create(product)
        except DuplicateProductError as exc:
            identity = (product.country, product.platform, product.store_code, product.sku.casefold())
            existing = next((
                row for row in await state.products.list_enabled()
                if (row.country, row.platform, row.store_code, row.sku.casefold()) == identity
            ), None)
            raise api_error(409, ErrorCode.PRODUCT_DUPLICATED, str(exc),
                            product_id=existing.id if existing else None) from exc
        return ok(_product_json(product))

    async def ensure_scan_supported(product_id: str) -> None:
        if state.mode == "real":
            product = await state.products.get(product_id)
            if product is not None and not supports_live_scan(product):
                raise api_error(409, ErrorCode.PRODUCT_UNSUPPORTED_PLATFORM, "此平台或站点暂未支持扫描")

    @app.get("/api/scans", response_model=ApiResponse[list[ScanResponse]])
    async def scans(product_id: str | None = None) -> ApiResponse:
        history = await state.scans.list_for_product(product_id) if product_id else await state.scans.list_all()
        return ok(await scan_rows(history))

    @app.post("/api/artifacts/cleanup", response_model=ApiResponse[Any])
    async def cleanup_artifacts() -> ApiResponse:
        if state.artifact_cleanup is None:
            raise HTTPException(status_code=404, detail="artifact cleanup unavailable")
        result = await state.artifact_cleanup.execute()
        return ok({
            "deleted_count": result.deleted_count,
            "deleted_ids": result.deleted_ids,
            "scanned_count": result.scanned_count,
        })

    @app.delete("/api/artifacts/{artifact_id:path}", response_model=ApiResponse[Any])
    async def delete_artifact(artifact_id: str) -> ApiResponse:
        try:
            if state.artifact_cleanup is not None and await state.artifact_cleanup.delete_one(artifact_id):
                return ok({"artifact_id": artifact_id, "deleted": True})
        except ValueError as error:
            raise api_error(404, ErrorCode.ARTIFACT_NOT_FOUND, "证据图片不可删除") from error
        except OSError as error:
            raise api_error(500, ErrorCode.ARTIFACT_DELETE_FAILED, "证据文件删除失败") from error
        raise api_error(404, ErrorCode.ARTIFACT_NOT_FOUND, "证据图片不存在或已删除")

    @app.get("/api/scans/{scan_id}/screenshots/{kind}")
    async def scan_screenshot(scan_id: str, kind: str):
        if kind not in {"full", "roi"}:
            raise HTTPException(status_code=404, detail="unknown screenshot kind")
        scan = await state.scans.get(scan_id)
        if scan is None:
            raise api_error(404, ErrorCode.SCAN_NOT_FOUND, "扫描记录不存在")
        raw_path = scan.observation.full_screenshot_path if kind == "full" else scan.observation.roi_screenshot_path
        candidate = _screenshot_path(runtime_config.artifact_root.resolve(), raw_path)
        row, = await scan_rows([scan])
        if candidate is None or not row["screenshots"][f"{kind}_url"]:
            raise HTTPException(status_code=404, detail="screenshot unavailable")
        return FileResponse(candidate, media_type="image/png")

    @app.get("/api/alerts", response_model=ApiResponse[list[AlertResponse]])
    async def alerts() -> ApiResponse:
        return ok([_alert_json(alert) for alert in await state.alerts.list_all()])

    @app.get("/api/alerts/archived", response_model=ApiResponse[Any])
    async def archived_alerts(limit: int = Query(default=100, ge=1, le=500)) -> ApiResponse:
        return ok([{
            "id": row.id,
            "alert_id": row.alert_id,
            "type": row.type.value,
            "status": row.status.value,
            "product_id": row.product_id,
            "failure_count": row.failure_count,
            "operator_note": row.operator_note,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
            "archived_at": row.archived_at,
            "archive_reason": row.archive_reason,
        } for row in await state.alerts.list_archived(limit=limit)])

    @app.post("/api/alerts/archive", response_model=ApiResponse[Any])
    async def archive_alerts() -> ApiResponse:
        result = await ArchiveAlerts(
            state.alerts, retention_hours=runtime_config.alert_retention_hours
        ).execute()
        return ok({
            "archived_count": result.archived_count,
            "archived_ids": result.archived_ids,
            "skipped_count": result.skipped_count,
        })

    @app.post("/api/products/{product_id}/scan", response_model=ApiResponse[ScanResultResponse])
    async def scan(product_id: str) -> ApiResponse:
        await ensure_scan_supported(product_id)
        try:
            result = await state.scan_product.execute(product_id)
        except KeyError as error:
            raise api_error(404, ErrorCode.PRODUCT_NOT_FOUND, str(error).strip("'")) from error
        except ScanInProgressError as error:
            raise api_error(409, ErrorCode.SCAN_IN_PROGRESS, str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return ok({
            "product_id": result.product.id,
            "status": result.product.status.value,
            "scan": _scan_json(result.scan),
            "alert": _alert_json(result.alert) if result.alert else None,
        })

    @app.post("/api/products/{product_id}/demo-result", response_model=ApiResponse[Any])
    async def set_demo_result(product_id: str, request: DemoResultRequest) -> ApiResponse:
        if state.mode != "demo" or not hasattr(state.scanner, "set_next_result"):
            raise HTTPException(status_code=404, detail="demo result is unavailable in real mode")
        product = await state.products.get(product_id)
        if product is None:
            raise HTTPException(status_code=404, detail=f"unknown product: {product_id}")
        state.scanner.set_next_result(product_id, ProductScanStatus(request.result))
        return ok({"product_id": product_id, "next_result": request.result})

    @app.post("/api/alerts/{alert_id}/verify", response_model=ApiResponse[AlertResponse])
    async def verify(alert_id: str) -> ApiResponse:
        alert = await state.alerts.get(alert_id)
        if alert is not None:
            await ensure_scan_supported(alert.product_id)
        if state.demo_auto_recover:
            demo_alert = await state.alerts.get(alert_id)
            if demo_alert is not None:
                state.scanner.set_outcome(demo_alert.product_id, ProductScanStatus.HEALTHY)
        try:
            alert = await state.verify_alert.execute(alert_id)
        except KeyError as error:
            raise api_error(404, ErrorCode.ALERT_NOT_FOUND, str(error).strip("'")) from error
        except ScanInProgressError as error:
            raise api_error(409, ErrorCode.SCAN_IN_PROGRESS, str(error)) from error
        return ok(_alert_json(alert))

    @app.post("/api/alerts/{alert_id}/dismiss", response_model=ApiResponse[AlertResponse])
    async def dismiss(alert_id: str, request: dict) -> ApiResponse:
        try:
            alert = await state.dismiss_alert.execute(alert_id, DismissRequest(
                operator=str(request.get("operator") or "local-operator"),
                reason=str(request.get("reason") or "confirmed_false_positive"),
                note=str(request.get("note") or ""),
            ))
        except KeyError as error:
            raise api_error(404, ErrorCode.ALERT_NOT_FOUND, str(error).strip("'")) from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return ok(_alert_json(alert))

    if pilot is not None:
        @app.middleware("http")
        async def restrict_pilot_devices(request: Request, call_next):
            host = request.client.host if request.client else ""
            if not pilot.permits(host, request.url.path):
                body = ErrorResponse(error={"code": ErrorCode.UNAUTHORIZED, "message": "该设备或路径未开放试用"})
                return JSONResponse(body.model_dump(mode="json"), status_code=403)
            return await call_next(request)

        app.include_router(build_pilot_router(state, pilot, scan_screenshot, create_product, product_mutations))
    return app


def create_demo_app() -> FastAPI:
    """本地演示入口：使用确定性 DemoScanner，复查时自动模拟商品已恢复。"""
    return create_monitoring_app(MonitoringContainer.demo(), demo_auto_recover=True)


def _demo_products() -> list[Product]:
    products: list[Product] = []
    for country in ("DE", "IT"):
        for index in range(1, 11):
            product_id = f"{country}-{index:03d}"
            products.append(
                Product(
                    id=product_id,
                    country=country,
                    platform="amazon" if index % 2 else "shopify",
                    sku=f"{country}-SKU-{index:03d}",
                    url=f"https://demo.local/{country.lower()}/product-{index:03d}",
                    page_type="product_detail",
                    roi_profile_id="product_detail_default",
                    name=f"{country} home product {index}",
                )
            )
    return products


def awaitable_products(repository: MemoryProductRepository) -> list[Product]:
    return list(repository._products.values())


def _product_json(product: Product, *, demo: bool = False) -> dict:
    can_scan = demo or supports_live_scan(product)
    reason = None
    if not can_scan:
        reason = (
            f"Amazon {product.country} 站未配置 Live 扫描"
            if product.platform == "amazon" else f"{product.platform} 暂未接通 Live 扫描"
        )
    return {
        "id": product.id,
        "country": product.country,
        "platform": product.platform,
        "sku": product.sku,
        "asin": product.asin or (amazon_asin(product.url) if product.platform == "amazon" else ""),
        "store_code": product.store_code,
        "added_by": product.added_by,
        "can_scan": can_scan,
        "can_batch_scan": supports_live_scan(product),
        "scan_unavailable_reason": reason,
        "target_postal_code": (
            resolve_target_postal_code(product.country) if product.platform == "amazon" else ""
        ),
        "name": product.name,
        "url": product.url,
        "page_type": product.page_type,
        "roi_profile": product.roi_profile_id,
        "enabled": product.enabled,
        "status": product.status.value,
    }


def _screenshot_path(root: Path, raw: str | None) -> Path | None:
    if not raw:
        return None
    value = Path(raw)
    # 旧观察记录有时包含从项目目录起算的完整相对路径。
    if not value.is_absolute() and (Path.cwd() / value).is_relative_to(root):
        value = Path.cwd() / value
    return evidence_path(root, str(value))


def _utc_iso(value: datetime) -> str:
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def _scan_json(scan: Scan) -> dict:
    observation = scan.observation
    return {
        "scan_id": scan.id,
        "product_id": scan.product_id,
        "status": scan.status.value,
        "ocr_text": observation.ocr_text,
        "matched_phrase": observation.matched_phrase,
        "ocr_confidence": observation.confidence,
        "error_code": observation.error_code,
        "error_message": observation.error_message,
        "full_screenshot_path": observation.full_screenshot_path,
        "roi_screenshot_path": observation.roi_screenshot_path,
        "cookie_summary": [
            {key: value for key, value in item.items() if key != "value_hash"}
            for item in observation.cookie_summary
        ],
        "screenshots": {
            "full_url": f"/api/scans/{scan.id}/screenshots/full" if observation.full_screenshot_path else None,
            "roi_url": f"/api/scans/{scan.id}/screenshots/roi" if observation.roi_screenshot_path else None,
        },
        "started_at": _utc_iso(scan.started_at),
        "finished_at": _utc_iso(scan.finished_at),
    }


def _alert_json(alert: Alert | None) -> dict | None:
    if alert is None:
        return None
    return {
        "id": alert.id,
        "type": alert.type.value,
        "status": alert.status.value,
        "product_id": alert.product_id,
        "failure_count": alert.failure_count,
        "operator_note": alert.operator_note,
    }
