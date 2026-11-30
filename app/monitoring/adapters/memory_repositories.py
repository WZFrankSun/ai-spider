from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone

from app.monitoring.application.ports import DuplicateProductError
from app.monitoring.domain.models import Alert, AlertArchive, AlertStatus, AlertType, Product, Scan


_TERMINAL_ALERT_STATUSES = (AlertStatus.RESOLVED, AlertStatus.DISMISSED)


class MemoryProductRepository:
    def __init__(self, products: list[Product]):
        self._products = {product.id: product for product in products}
        self._deleted_ids: set[str] = set()

    async def list_all(self) -> list[Product]:
        return list(self._products.values())

    async def delete_many(self, product_ids: list[str]) -> None:
        if any(product_id not in self._products for product_id in product_ids):
            raise KeyError("Selected product no longer exists")
        self._deleted_ids.update(product_ids)
        for product_id in product_ids:
            del self._products[product_id]

    async def seed(self, product: Product) -> None:
        if product.id not in self._deleted_ids:
            self._products.setdefault(product.id, product)

    async def get(self, product_id: str) -> Product | None:
        return self._products.get(product_id)

    async def list_enabled(self) -> list[Product]:
        return [product for product in self._products.values() if product.enabled]

    async def create(self, product: Product) -> None:
        identity = (product.country, product.platform, product.store_code, product.sku.casefold())
        for existing in self._products.values():
            if (existing.country, existing.platform, existing.store_code, existing.sku.casefold()) == identity:
                raise DuplicateProductError("该店铺与站点已存在此 SKU")
        await self.save(product)

    async def save(self, product: Product) -> None:
        self._products[product.id] = product


class MemoryScanRepository:
    def __init__(self):
        self._scans: list[Scan] = []

    async def add(self, scan: Scan) -> None:
        self._scans.append(scan)

    async def latest_for(self, product_id: str) -> Scan | None:
        matches = [scan for scan in self._scans if scan.product_id == product_id]
        return matches[-1] if matches else None

    async def list_all(self) -> list[Scan]:
        return list(self._scans)


class MemoryAlertRepository:
    def __init__(self):
        self._alerts: dict[str, Alert] = {}
        self._archives: list[AlertArchive] = []
        self.transitions: list[dict] = []

    async def find_active_inventory_alert(self, product_id: str) -> Alert | None:
        for alert in self._alerts.values():
            if (
                alert.product_id == product_id
                and alert.type == AlertType.PRODUCT_ADD_TO_CART_MISSING
                and alert.status not in _TERMINAL_ALERT_STATUSES
            ):
                return deepcopy(alert)
        return None

    async def save(self, alert: Alert) -> None:
        now = datetime.now(timezone.utc)
        existing = self._alerts.get(alert.id)
        alert.created_at = existing.created_at if existing else now
        alert.updated_at = now
        # 与 SQL 查询返回快照的行为一致，调用者未保存的修改不能改变仓储状态。
        self._alerts[alert.id] = deepcopy(alert)

    async def get(self, alert_id: str) -> Alert | None:
        return deepcopy(self._alerts.get(alert_id))

    async def record_transition(self, alert, *, from_status, reason, operator, scan_id=None):
        self.transitions.append({
            "alert_id": alert.id, "from_status": from_status, "to_status": alert.status.value,
            "reason": reason, "operator": operator, "scan_id": scan_id,
        })

    async def list_all(self) -> list[Alert]:
        return deepcopy(list(self._alerts.values()))

    async def list_archivable(self, *, before: datetime) -> list[Alert]:
        before = before.replace(tzinfo=timezone.utc) if before.tzinfo is None else before
        return deepcopy([
            alert for alert in self._alerts.values()
            if alert.status in _TERMINAL_ALERT_STATUSES
            and alert.updated_at is not None and alert.updated_at < before
        ])

    async def archive(self, alerts: list[Alert], *, reason: str) -> int:
        now = datetime.now(timezone.utc)
        snapshots = []
        for alert in {candidate.id: candidate for candidate in alerts}.values():
            current = self._alerts.get(alert.id)
            if (
                current is None or current != alert or current.status not in _TERMINAL_ALERT_STATUSES
                or current.created_at is None or current.updated_at is None
            ):
                continue
            snapshots.append(AlertArchive(
                id=len(self._archives) + len(snapshots) + 1, alert_id=current.id,
                type=current.type, status=current.status, product_id=current.product_id,
                failure_count=current.failure_count, operator_note=current.operator_note,
                metadata=deepcopy(current.metadata), created_at=current.created_at,
                updated_at=current.updated_at, archived_at=now, archive_reason=reason,
            ))
        self._archives.extend(snapshots)
        for snapshot in snapshots:
            del self._alerts[snapshot.alert_id]
        return len(snapshots)

    async def list_archived(self, *, limit: int = 100) -> list[AlertArchive]:
        return deepcopy(self._archives[::-1][:max(0, limit)])

    async def delete(self, alert_ids: list[str]) -> int:
        return sum(self._alerts.pop(alert_id, None) is not None for alert_id in set(alert_ids))
