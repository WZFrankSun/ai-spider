from __future__ import annotations

from asyncio import CancelledError, Semaphore, wait_for
from dataclasses import dataclass
from datetime import datetime, timezone
from time import time_ns

from app.monitoring.application.alert_transitions import record_alert_transition
from app.monitoring.application.delivery_diagnostics import diagnostic_round
from app.monitoring.application.ports import (
    AlertRepository,
    ProductRepository,
    ScanRepository,
    Scanner,
)
from app.monitoring.application.retry_policy import scan_task_id, scan_with_retry
from app.monitoring.domain.models import (
    Alert,
    AlertStatus,
    AlertType,
    Product,
    ProductScanStatus,
    Scan,
    ScanObservation,
    new_alert_id,
)


class ScanInProgressError(RuntimeError):
    def __init__(self, product_id: str):
        super().__init__(f"scan already in progress: {product_id}")
        self.product_id = product_id


class ScanCoordinator:
    def __init__(self, max_concurrency: int = 3):
        self._active: set[str] = set()
        self._reserved: dict[str, str] = {}
        self.slots = Semaphore(max_concurrency)

    def reserve(self, task_id: str, product_ids: list[str]) -> None:
        for id in product_ids:
            if id in self._active or (id in self._reserved and self._reserved[id] != task_id):
                raise ScanInProgressError(id)
        self._reserved.update(dict.fromkeys(product_ids, task_id))

    def release_batch(self, task_id: str) -> None:
        self._reserved = {id: owner for id, owner in self._reserved.items() if owner != task_id}

    def acquire(self, product_id: str) -> None:
        # 只有预约该商品的批次可以执行，其他入口仍需等待预约释放。
        owner = self._reserved.get(product_id)
        if product_id in self._active or (owner is not None and owner != scan_task_id.get()):
            raise ScanInProgressError(product_id)
        self._active.add(product_id)

    def is_active(self, product_id: str) -> bool:
        return product_id in self._active

    def release(self, product_id: str) -> None:
        self._active.discard(product_id)


@dataclass
class ScanSummary:
    product: Product
    scan: Scan
    observation: ScanObservation
    alert: Alert | None = None


class ScanProduct:
    def __init__(
        self,
        product_repository: ProductRepository,
        scan_repository: ScanRepository,
        alert_repository: AlertRepository,
        scanner: Scanner,
        coordinator: ScanCoordinator | None = None,
        retry_attempts: int = 3,
        retry_backoff_seconds: float = 0.0,
    ):
        self.products = product_repository
        self.scans = scan_repository
        self.alerts = alert_repository
        self.scanner = scanner
        self.coordinator = coordinator or ScanCoordinator()
        self.retry_attempts = retry_attempts
        self.retry_backoff_seconds = retry_backoff_seconds

    async def execute(self, product_id: str, *, timeout_seconds: float | None = None) -> ScanSummary:
        self.coordinator.acquire(product_id)
        try:
            async with self.coordinator.slots:
                # 排队等浏览器额度不消耗本轮实际扫描超时。
                return await wait_for(self._execute(product_id), timeout_seconds)
        finally:
            self.coordinator.release(product_id)

    async def _execute(self, product_id: str) -> ScanSummary:
        product = await self.products.get(product_id)
        if product is None:
            raise KeyError(f"unknown product: {product_id}")
        if not product.enabled:
            raise ValueError(f"product disabled: {product_id}")

        product.status = ProductScanStatus.SCANNING
        try:
            await self.products.save(product)
            started_at = datetime.now(timezone.utc)
            with diagnostic_round() as diagnostics:
                observation = await scan_with_retry(
                    self.scanner,
                    product,
                    attempts=self.retry_attempts,
                    backoff_seconds=self.retry_backoff_seconds,
                )
            observation.started_at = started_at
            product.status = observation.status
            scan = _make_scan(product, observation)
            await self.scans.add(scan)
            alert = await self._apply_alert_policy(product, observation, scan.id)
            await self.products.save(product)
            diagnostics.persisted(product.id, scan.id)
            return ScanSummary(product=product, scan=scan, observation=observation, alert=alert)
        except (Exception, CancelledError):
            product.status = ProductScanStatus.TECHNICAL_FAILURE
            await self.products.save(product)
            raise

    async def _apply_alert_policy(
        self,
        product: Product,
        observation: ScanObservation,
        scan_id: str,
    ) -> Alert | None:
        # 常规监测只写入库存风险，恢复需要走复查，避免一次普通扫描关闭待处理告警。
        if observation.status != ProductScanStatus.INVENTORY_RISK:
            return None

        alert = await self.alerts.find_active_inventory_alert(product.id)
        previous = alert.status if alert is not None else None
        if alert is None:
            alert = Alert(
                id=new_alert_id(),
                type=AlertType.PRODUCT_ADD_TO_CART_MISSING,
                status=AlertStatus.OPEN,
                product_id=product.id,
                metadata={"first_risk_scan_id": scan_id},
            )
        else:
            alert.failure_count += 1
            if alert.status == AlertStatus.PENDING_VERIFICATION:
                alert.status = AlertStatus.REOPENED
        alert.metadata["latest_risk_scan_id"] = scan_id
        await self.alerts.save(alert)
        await record_alert_transition(
            self.alerts, alert, previous=previous,
            reason="首次检测到无法加购" if previous is None else "持续异常累计",
            operator="system", scan_id=scan_id,
        )
        return alert


def _make_scan(product: Product, observation: ScanObservation) -> Scan:
    now = datetime.now(timezone.utc)
    started_at = observation.started_at or now
    finished_at = observation.finished_at or now
    return Scan(
        id=f"scan-{product.id}-{time_ns()}",
        product_id=product.id,
        status=observation.status,
        observation=observation,
        started_at=started_at,
        finished_at=finished_at,
    )
