from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from .models import ProductScanStatus

BatchStatus = Literal["queued", "running", "finished", "failed"]


@dataclass(frozen=True)
class ScanBatchItem:
    product_id: str
    status: ProductScanStatus
    finished_at: datetime
    error_code: str | None = None
    error_message: str | None = None
    scan_id: str | None = None


@dataclass
class ScanBatch:
    id: str
    total: int
    started_at: datetime
    requested_by: str = ""
    status: BatchStatus = "running"
    finished_count: int = 0
    healthy: int = 0
    inventory_risk: int = 0
    technical_failure: int = 0
    failed_product_ids: list[str] = field(default_factory=list)
    finished_at: datetime | None = None
    error_code: str | None = None
    error_message: str | None = None
    queued_at: datetime | None = None
    requested_product_ids: list[str] | None = None

    def record(self, item: ScanBatchItem) -> None:
        self.finished_count += 1
        if item.status == ProductScanStatus.HEALTHY:
            self.healthy += 1
        elif item.status == ProductScanStatus.INVENTORY_RISK:
            self.inventory_risk += 1
        else:
            self.technical_failure += 1
            self.failed_product_ids.append(item.product_id)
