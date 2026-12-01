from __future__ import annotations

from asyncio import CancelledError

from app.monitoring.application.alert_transitions import record_alert_transition
from app.monitoring.application.delivery_diagnostics import diagnostic_round
from app.monitoring.application.ports import (
    AlertRepository,
    ProductRepository,
    ScanRepository,
    Scanner,
)
from app.monitoring.application.scan_product import ScanCoordinator, _make_scan
from app.monitoring.domain.models import AlertStatus, ProductScanStatus
from app.monitoring.domain.policies import can_resolve_alert


class VerifyAlert:
    def __init__(
        self,
        product_repository: ProductRepository,
        scan_repository: ScanRepository,
        alert_repository: AlertRepository,
        scanner: Scanner,
        coordinator: ScanCoordinator | None = None,
    ):
        self.products = product_repository
        self.scans = scan_repository
        self.alerts = alert_repository
        self.scanner = scanner
        self.coordinator = coordinator or ScanCoordinator()

    async def execute(self, alert_id: str):
        alert = await self.alerts.get(alert_id)
        if alert is None:
            raise KeyError(f"unknown alert: {alert_id}")
        self.coordinator.acquire(alert.product_id)
        try:
            product = await self.products.get(alert.product_id)
            if product is None:
                raise KeyError(f"unknown product: {alert.product_id}")
            previous = alert.status
            alert.metadata.pop("closed_at", None)
            alert.metadata.pop("recovery_scan_id", None)
            alert.status = AlertStatus.PENDING_VERIFICATION
            await self.alerts.save(alert)
            await record_alert_transition(
                self.alerts, alert, previous=previous,
                reason="运营已处理，等待复查", operator="local-operator",
            )
            product.status = ProductScanStatus.SCANNING
            try:
                await self.products.save(product)
                with diagnostic_round() as diagnostics:
                    observation = await self.scanner.scan(product)
                product.status = observation.status
                scan = _make_scan(product, observation)
                await self.scans.add(scan)
                if can_resolve_alert(alert, observation):
                    alert.status = AlertStatus.RESOLVED
                    alert.metadata.update(recovery_scan_id=scan.id, closed_at=scan.finished_at.isoformat())
                    reason = "复查确认加购入口恢复"
                elif observation.status == ProductScanStatus.INVENTORY_RISK:
                    alert.status = AlertStatus.REOPENED
                    alert.failure_count += 1
                    alert.metadata["latest_risk_scan_id"] = scan.id
                    reason = "复查仍未恢复"
                else:
                    alert.status = AlertStatus.PENDING_VERIFICATION
                    reason = "技术故障，无法判定"
                await self.products.save(product)
                await self.alerts.save(alert)
                await record_alert_transition(
                    self.alerts, alert, previous=AlertStatus.PENDING_VERIFICATION,
                    reason=reason, operator="system", scan_id=scan.id,
                )
                diagnostics.persisted(product.id, scan.id)
                return alert
            except (Exception, CancelledError):
                product.status = ProductScanStatus.TECHNICAL_FAILURE
                await self.products.save(product)
                alert.status = AlertStatus.PENDING_VERIFICATION
                await self.alerts.save(alert)
                raise
        finally:
            self.coordinator.release(alert.product_id)
