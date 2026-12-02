from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Callable, Protocol

from app.monitoring.domain.models import Alert, AlertArchive, Product, Scan, ScanObservation
from app.monitoring.domain.scan_batches import ScanBatch, ScanBatchItem

if TYPE_CHECKING:
    from app.monitoring.application.history_cleanup import HistoryPlan, HistoryReport, HistorySnapshot


class HistoryRepository(Protocol):
    async def cleanup_history(
        self, planner: Callable[[HistorySnapshot], HistoryPlan], *, dry_run: bool,
    ) -> HistoryReport: ...


class ScanBatchRepository(Protocol):
    async def create(self, batch: ScanBatch) -> None: ...

    async def get(self, task_id: str, *, item_limit: int | None) -> tuple[ScanBatch, list[ScanBatchItem]] | None: ...

    async def has_running(self) -> bool: ...

    async def running_id(self) -> str | None: ...

    async def list_pending(self) -> list[ScanBatch]: ...

    async def recent_for(self, requested_by: str, *, limit: int) -> list[ScanBatch]: ...

    async def claim_next(self, now: datetime) -> ScanBatch | None: ...

    async def record_product_result(self, task_id: str, item: ScanBatchItem) -> None: ...

    async def finish(self, task_id: str, finished_at: datetime, error_message: str | None = None) -> None: ...

    async def recover_interrupted(self, finished_at: datetime, error_message: str) -> None: ...


ScanTarget = Product


@dataclass(frozen=True)
class ArtifactMetadata:
    country: str
    platform: str
    sku: str
    artifact_type: str
    captured_at: datetime
    extension: str = "png"


@dataclass(frozen=True)
class ArtifactRef:
    artifact_id: str
    path: str


@dataclass(frozen=True)
class ArtifactRecord:
    artifact_id: str
    product_id: str
    country: str
    platform: str
    sku: str
    artifact_type: str
    path: str
    created_at: datetime
    deleted_at: datetime | None = None
    scan_status: str = ""


class ArtifactStore(Protocol):
    async def save(self, content: bytes, metadata: ArtifactMetadata) -> ArtifactRef:
        ...

    async def delete(self, artifact_id: str) -> None:
        ...


class ArtifactRepository(Protocol):
    async def for_filenames(self, filenames: set[str]) -> list[ArtifactRecord]: ...

    async def add(
        self, product_id: str, metadata: ArtifactMetadata, ref: ArtifactRef, *, scan_status: str = "",
    ) -> None:
        ...

    async def add_many(self, records: list[ArtifactRecord]) -> None:
        ...

    async def list_for_product(self, product_id: str) -> list[ArtifactRecord]:
        ...

    async def get(self, artifact_id: str) -> ArtifactRecord | None:
        ...

    async def list_all(self) -> list[ArtifactRecord]:
        ...

    async def mark_deleted(self, artifact_id: str, deleted_at: datetime) -> None:
        ...

    async def list_active(self) -> list[ArtifactRecord]:
        ...

    async def list_healthy_before(self, product_id: str, *, before: datetime) -> list[ArtifactRecord]:
        ...

    async def list_by_scan_status(self, scan_status: str) -> list[ArtifactRecord]:
        ...


@dataclass(frozen=True)
class ImageRegion:
    content: bytes
    mime_type: str = "image/png"


@dataclass(frozen=True)
class OcrResult:
    text: str
    confidence: float | None = None
    language: str | None = None
    boxes: list[dict] | None = None


class OcrEngine(Protocol):
    async def recognize(self, image: ImageRegion) -> OcrResult:
        ...


class Scanner(Protocol):
    async def scan(self, target: ScanTarget) -> ScanObservation:
        ...


class DuplicateProductError(ValueError):
    pass


class ProductRepository(Protocol):
    async def list_all(self) -> list[Product]:
        ...

    async def delete_many(self, product_ids: list[str]) -> None:
        ...

    async def seed(self, product: Product) -> None:
        ...

    async def create(self, product: Product) -> None:
        ...

    async def get(self, product_id: str) -> Product | None:
        ...

    async def list_enabled(self) -> list[Product]:
        ...

    async def save(self, product: Product) -> None:
        ...


class ScanRepository(Protocol):
    async def screenshot_paths(self, filenames: set[str]) -> list[str]: ...

    async def get(self, scan_id: str) -> Scan | None: ...

    async def list_for_product(self, product_id: str) -> list[Scan]: ...

    async def latest_for_products(self, product_ids: list[str], *, reliable_only: bool = False) -> dict[str, Scan]: ...

    async def add(self, scan: Scan) -> None:
        ...

    async def latest_for(self, product_id: str) -> Scan | None:
        ...

    async def list_all(self) -> list[Scan]:
        ...


class AlertRepository(Protocol):
    async def evidence_transitions(self) -> list[dict]:
        ...

    async def find_active_inventory_alert(self, product_id: str) -> Alert | None:
        ...

    async def save(self, alert: Alert) -> None:
        ...

    async def get(self, alert_id: str) -> Alert | None:
        ...

    async def list_all(self) -> list[Alert]:
        ...

    async def record_transition(
        self, alert: Alert, *, from_status: str | None, reason: str, operator: str,
        scan_id: str | None = None,
    ) -> None:
        ...

    async def list_archivable(self, *, before: datetime) -> list[Alert]:
        """查询更新时间早于截止时间的终结告警。"""
        ...

    async def archive(self, alerts: list[Alert], *, reason: str) -> int:
        """把仍符合候选快照的告警移入归档，返回实际移动数量。"""
        ...

    async def list_archived(self, *, limit: int | None = 100) -> list[AlertArchive]:
        ...

    async def delete(self, alert_ids: list[str]) -> int:
        """仅供纠正误操作，删除后不保留归档快照。"""
        ...
