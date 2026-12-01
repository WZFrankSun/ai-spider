from datetime import datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, Field

from .errors import ErrorCode
from app.monitoring.domain.scan_batches import BatchStatus, ScanBatchItem

T = TypeVar("T")


class ApiResponse(BaseModel, Generic[T]):
    success: Literal[True] = True
    data: T


class ApiError(BaseModel):
    code: ErrorCode
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorResponse(BaseModel):
    success: Literal[False] = False
    error: ApiError


def ok(data: T) -> ApiResponse[T]:
    return ApiResponse(data=data)


class ProductResponse(BaseModel):
    id: str
    country: str
    platform: str
    sku: str
    asin: str
    store_code: str
    added_by: str
    can_scan: bool
    can_batch_scan: bool
    scan_unavailable_reason: str | None
    target_postal_code: str
    name: str
    url: str
    page_type: str
    roi_profile: str
    enabled: bool
    status: str


class AlertResponse(BaseModel):
    id: str
    type: str
    status: str
    product_id: str
    failure_count: int
    operator_note: str | None


class ScanResponse(BaseModel):
    scan_id: str
    product_id: str
    status: str
    ocr_text: str
    matched_phrase: str | None
    ocr_confidence: float | None
    error_code: str | None
    error_message: str | None
    full_screenshot_path: str | None
    roi_screenshot_path: str | None
    cookie_summary: list[dict[str, Any]]
    screenshots: dict[str, str | None]
    started_at: str
    finished_at: str


class ScanResultResponse(BaseModel):
    product_id: str
    status: str
    scan: ScanResponse
    alert: AlertResponse | None


class ConfirmedScanResponse(BaseModel):
    scan_id: str
    status: str
    finished_at: str


class MonitoredProductResponse(ProductResponse):
    latest_scan: ScanResponse | None
    latest_reliable_scan: ConfirmedScanResponse | None


class ScanBatchAccepted(BaseModel):
    task_id: str
    status: BatchStatus
    total: int


class ScanBatchResponse(ScanBatchAccepted):
    finished_count: int
    healthy: int
    inventory_risk: int
    technical_failure: int
    failed_product_ids: list[str]
    requested_by: str
    started_at: datetime
    finished_at: datetime | None
    error_code: str | None
    error_message: str | None
    items: list[ScanBatchItem]
    queued_at: datetime | None = None


class ScanQueueItem(ScanBatchAccepted):
    country: str | None
    queue_position: int | None
    finished_count: int
    queued_at: datetime | None
