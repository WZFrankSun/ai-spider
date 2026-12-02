from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from app.monitoring.application.ports import ArtifactMetadata, ArtifactRecord, ArtifactRef, DuplicateProductError
from app.monitoring.domain.models import Alert, AlertArchive, AlertStatus, AlertType, Product, ProductScanStatus, Scan
from app.monitoring.domain.scan_batches import ScanBatch, ScanBatchItem


_TERMINAL_ALERT_STATUSES = (AlertStatus.RESOLVED, AlertStatus.DISMISSED)


class MemoryScanBatchRepository:
    def __init__(self):
        self.batches: dict[str, ScanBatch] = {}
        self.items: dict[str, dict[str, ScanBatchItem]] = {}

    async def create(self, batch: ScanBatch) -> None:
        self.batches[batch.id] = deepcopy(batch)
        self.items[batch.id] = {}

    async def get(self, task_id: str, *, item_limit: int | None):
        if task_id not in self.batches:
            return None
        items = list(self.items[task_id].values())[:item_limit]
        return deepcopy(self.batches[task_id]), items

    async def has_running(self) -> bool:
        return await self.running_id() is not None

    async def running_id(self) -> str | None:
        return next((batch.id for batch in self.batches.values() if batch.status == "running"), None)

    async def list_pending(self) -> list[ScanBatch]:
        pending = [row for row in self.batches.values() if row.status == "queued"]
        return deepcopy(sorted(pending, key=lambda row: (row.queued_at or row.started_at, row.id)))

    async def recent_for(self, requested_by: str, *, limit: int) -> list[ScanBatch]:
        owned = [row for row in self.batches.values() if row.requested_by == requested_by]
        return deepcopy(sorted(owned, key=lambda row: (row.queued_at or row.started_at, row.id), reverse=True)[:limit])

    async def claim_next(self, now: datetime) -> ScanBatch | None:
        if await self.has_running():
            return None
        pending = await self.list_pending()
        if not pending:
            return None
        row = self.batches[pending[0].id]
        row.status = "running"
        row.started_at = now
        return deepcopy(row)

    async def record_product_result(self, task_id: str, item: ScanBatchItem) -> None:
        batch, items = self.batches[task_id], self.items[task_id]
        if batch.status == "running" and item.product_id not in items:
            items[item.product_id] = item
            batch.record(item)

    async def finish(self, task_id: str, finished_at: datetime, error_message: str | None = None) -> None:
        batch = self.batches[task_id]
        if batch.status == "running":
            batch.status = "failed" if error_message else "finished"
            batch.finished_at = finished_at
            batch.error_code = "INTERNAL_ERROR" if error_message else None
            batch.error_message = error_message

    async def recover_interrupted(self, finished_at: datetime, error_message: str) -> None:
        for batch in self.batches.values():
            await self.finish(batch.id, finished_at, error_message)


class MemoryHistoryRepository:
    def __init__(self, scans, alerts, batches, artifacts):
        self.scans = scans
        self.alerts = alerts
        self.batches = batches
        self.artifacts = artifacts

    async def cleanup_history(self, planner, *, dry_run):
        from app.monitoring.application.history_cleanup import HistoryReport, HistorySnapshot

        snapshot = HistorySnapshot(
            self.scans._scans, list(self.alerts._alerts.values()), self.alerts._archives,
            [dict(row, id=i) for i, row in enumerate(self.alerts.transitions)],
            list(self.batches.batches.values()),
            [(key, product, item.scan_id) for key, items in self.batches.items.items()
             for product, item in items.items()], list(self.artifacts._records.values()),
        )
        plan = planner(snapshot)
        if dry_run:
            return HistoryReport(plan.counts, dict.fromkeys(plan.ids, 0), plan.protected, plan.review)
        ids = plan.ids
        # 此段没有挂起点，内存仓储的使用方只会看到整个批次更新后的状态。
        for key in ids["scan_batches"]:
            del self.batches.items[key]
            del self.batches.batches[key]
        for key in ids["alerts"]:
            del self.alerts._alerts[key]
        self.alerts._archives[:] = [row for row in snapshot.archives if row.id not in ids["alert_archives"]]
        self.alerts.transitions[:] = [row for i, row in enumerate(self.alerts.transitions)
                                     if i not in ids["alert_transitions"]]
        self.scans._scans[:] = [row for row in snapshot.scans if row.id not in ids["scan_runs"]]
        for key in ids["artifacts"]:
            del self.artifacts._records[key]
        return HistoryReport(plan.counts, plan.counts, plan.protected, plan.review)


class MemoryArtifactRepository:
    def __init__(self):
        self._records: dict[str, ArtifactRecord] = {}

    async def add(
        self, product_id: str, metadata: ArtifactMetadata, ref: ArtifactRef, *, scan_status: str = "",
    ) -> None:
        await self.add_many([ArtifactRecord(
            ref.artifact_id, product_id, metadata.country, metadata.platform, metadata.sku,
            metadata.artifact_type, ref.path, metadata.captured_at, scan_status=scan_status,
        )])

    async def add_many(self, records: list[ArtifactRecord]) -> None:
        for record in records:
            current = self._records.get(record.artifact_id)
            self._records[record.artifact_id] = replace(
                record, deleted_at=current.deleted_at if current else record.deleted_at,
            )

    async def list_for_product(self, product_id: str) -> list[ArtifactRecord]:
        return [record for record in self._records.values() if record.product_id == product_id]

    async def get(self, artifact_id: str) -> ArtifactRecord | None:
        return self._records.get(artifact_id)

    async def for_filenames(self, filenames: set[str]) -> list[ArtifactRecord]:
        return [record for record in self._records.values() if Path(record.path).name.lower() in filenames]

    async def list_all(self) -> list[ArtifactRecord]:
        return list(self._records.values())

    async def mark_deleted(self, artifact_id: str, deleted_at: datetime) -> None:
        if artifact_id in self._records:
            self._records[artifact_id] = replace(self._records[artifact_id], deleted_at=deleted_at)

    async def list_active(self) -> list[ArtifactRecord]:
        return [record for record in self._records.values() if record.deleted_at is None]

    async def list_healthy_before(self, product_id: str, *, before: datetime) -> list[ArtifactRecord]:
        return [
            record for record in await self.list_active()
            if record.product_id == product_id and record.scan_status == "healthy" and record.created_at < before
        ]

    async def list_by_scan_status(self, scan_status: str) -> list[ArtifactRecord]:
        return [record for record in self._records.values() if record.scan_status == scan_status]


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
    async def screenshot_paths(self, filenames: set[str]) -> list[str]:
        return [
            path for scan in self._scans
            for path in (scan.observation.full_screenshot_path, scan.observation.roi_screenshot_path)
            if path and Path(path).name.lower() in filenames
        ]

    async def get(self, scan_id: str) -> Scan | None:
        return next((scan for scan in self._scans if scan.id == scan_id), None)

    async def list_for_product(self, product_id: str) -> list[Scan]:
        return [scan for scan in self._scans if scan.product_id == product_id]

    async def latest_for_products(self, product_ids: list[str], *, reliable_only: bool = False) -> dict[str, Scan]:
        wanted = set(product_ids)
        latest = {}
        for scan in self._scans:
            if scan.product_id not in wanted:
                continue
            if reliable_only and scan.status not in (ProductScanStatus.HEALTHY, ProductScanStatus.INVENTORY_RISK):
                continue
            previous = latest.get(scan.product_id)
            if previous is None or (scan.finished_at, scan.id) > (previous.finished_at, previous.id):
                latest[scan.product_id] = scan
        return latest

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
    async def evidence_transitions(self) -> list[dict]:
        return deepcopy(self.transitions)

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
            "created_at": datetime.now(timezone.utc),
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
                id=max((row.id for row in self._archives), default=0) + len(snapshots) + 1, alert_id=current.id,
                type=current.type, status=current.status, product_id=current.product_id,
                failure_count=current.failure_count, operator_note=current.operator_note,
                metadata=deepcopy(current.metadata), created_at=current.created_at,
                updated_at=current.updated_at, archived_at=now, archive_reason=reason,
            ))
        self._archives.extend(snapshots)
        for snapshot in snapshots:
            del self._alerts[snapshot.alert_id]
        return len(snapshots)

    async def list_archived(self, *, limit: int | None = 100) -> list[AlertArchive]:
        return deepcopy(self._archives[::-1][:None if limit is None else max(0, limit)])

    async def delete(self, alert_ids: list[str]) -> int:
        return sum(self._alerts.pop(alert_id, None) is not None for alert_id in set(alert_ids))
