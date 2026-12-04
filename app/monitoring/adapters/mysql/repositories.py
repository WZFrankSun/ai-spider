from __future__ import annotations

from dataclasses import asdict, fields
from datetime import datetime, timezone

from sqlalchemy import desc, func, select, union_all, update
from sqlalchemy.exc import IntegrityError
from app.monitoring.application.ports import DuplicateProductError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.monitoring.domain.models import (
    Alert,
    AlertArchive,
    AlertStatus,
    AlertType,
    Product,
    ProductScanStatus,
    Scan,
    ScanObservation,
)
from app.monitoring.adapters.mysql.models import (
    AlertArchiveModel, AlertModel, AlertTransitionModel, DeletedProductModel, ProductModel, ScanRunModel,
    ScanBatchModel, ScanBatchItemModel,
)
from app.monitoring.domain.scan_batches import ScanBatch, ScanBatchItem
from app.monitoring.adapters.mysql.evidence_queries import filename_filters


_TERMINAL_ALERT_STATUSES = (AlertStatus.RESOLVED.value, AlertStatus.DISMISSED.value)


class SqlAlchemyScanBatchRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self.session_factory = session_factory

    async def create(self, batch: ScanBatch) -> None:
        async with self.session_factory() as session, session.begin():
            session.add(ScanBatchModel(**asdict(batch)))

    async def get(self, task_id: str, *, item_limit: int | None):
        async with self.session_factory() as session, session.begin():
            # 与写入使用同一批次行锁，避免在两次读取之间插入新的商品结果。
            row = await session.get(ScanBatchModel, task_id, with_for_update=True)
            if row is None:
                return None
            batch = self._batch(row)
            if item_limit == 0:
                return batch, []
            items = await session.scalars(
                select(ScanBatchItemModel)
                .where(ScanBatchItemModel.batch_id == task_id)
                .order_by(ScanBatchItemModel.id)
                .limit(item_limit)
            )
            return batch, [
                ScanBatchItem(item.product_id, ProductScanStatus(item.status), self._utc(item.finished_at),
                              item.error_code, item.error_message, item.scan_id)
                for item in items
            ]

    async def has_running(self) -> bool:
        return await self.running_id() is not None

    async def running_id(self) -> str | None:
        async with self.session_factory() as session:
            return await session.scalar(
                select(ScanBatchModel.id).where(ScanBatchModel.status == "running").limit(1)
            )

    @staticmethod
    def _pending():
        return select(ScanBatchModel).where(ScanBatchModel.status == "queued").order_by(
            ScanBatchModel.queued_at, ScanBatchModel.id)

    async def list_pending(self) -> list[ScanBatch]:
        async with self.session_factory() as session:
            rows = await session.scalars(self._pending())
            return [self._batch(row) for row in rows]

    async def recent_for(self, requested_by: str, *, limit: int) -> list[ScanBatch]:
        table = ScanBatchModel
        query = select(table).where(table.requested_by == requested_by).order_by(
            func.coalesce(table.queued_at, table.started_at).desc(), table.id.desc(),
        ).limit(limit)
        async with self.session_factory() as session:
            return [self._batch(row) for row in await session.scalars(query) if row.requested_by == requested_by]

    async def claim_next(self, now: datetime) -> ScanBatch | None:
        async with self.session_factory() as session, session.begin():
            running = await session.scalar(select(ScanBatchModel.id)
                                           .where(ScanBatchModel.status == "running").limit(1).with_for_update())
            if running is not None:
                return None
            row = await session.scalar(self._pending().limit(1).with_for_update())
            if row is None:
                return None
            result = await session.execute(update(ScanBatchModel).where(
                ScanBatchModel.id == row.id, ScanBatchModel.status == "queued"
            ).values(status="running", started_at=now))
            if result.rowcount != 1:
                return None
            return self._batch(row)

    async def record_product_result(self, task_id: str, item: ScanBatchItem) -> None:
        # 锁定批次后在同一事务写入明细和汇总，避免并发完成或重复回调造成计数偏差。
        async with self.session_factory() as session, session.begin():
            row = await session.get(ScanBatchModel, task_id, with_for_update=True)
            if row is None or row.status != "running":
                return
            existing = await session.scalar(select(ScanBatchItemModel.id).where(
                ScanBatchItemModel.batch_id == task_id, ScanBatchItemModel.product_id == item.product_id,
            ))
            if existing is not None:
                return
            batch = self._batch(row)
            batch.record(item)
            row.finished_count = batch.finished_count
            row.healthy = batch.healthy
            row.inventory_risk = batch.inventory_risk
            row.technical_failure = batch.technical_failure
            row.failed_product_ids = batch.failed_product_ids
            session.add(ScanBatchItemModel(batch_id=task_id, **asdict(item)))

    async def finish(self, task_id: str, finished_at: datetime, error_message: str | None = None) -> None:
        async with self.session_factory() as session, session.begin():
            await session.execute(update(ScanBatchModel).where(
                ScanBatchModel.id == task_id, ScanBatchModel.status == "running",
            ).values(
                status="failed" if error_message else "finished", finished_at=finished_at,
                error_code="INTERNAL_ERROR" if error_message else None, error_message=error_message,
            ))

    async def recover_interrupted(self, finished_at: datetime, error_message: str) -> None:
        async with self.session_factory() as session, session.begin():
            await session.execute(update(ScanBatchModel).where(ScanBatchModel.status == "running").values(
                status="failed", finished_at=finished_at, error_code="INTERNAL_ERROR", error_message=error_message,
            ))

    @staticmethod
    def _batch(row: ScanBatchModel) -> ScanBatch:
        values = {field.name: getattr(row, field.name) for field in fields(ScanBatch)}
        values["failed_product_ids"] = list(row.failed_product_ids)
        values["started_at"] = SqlAlchemyScanBatchRepository._utc(row.started_at)
        if row.queued_at is not None:
            values["queued_at"] = SqlAlchemyScanBatchRepository._utc(row.queued_at)
        if row.finished_at is not None:
            values["finished_at"] = SqlAlchemyScanBatchRepository._utc(row.finished_at)
        return ScanBatch(**values)

    @staticmethod
    def _utc(value: datetime) -> datetime:
        # MySQL 的 DATETIME 读回时没有时区，写入时统一使用 UTC。
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


class SqlAlchemyProductRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self.session_factory = session_factory

    async def get(self, product_id: str) -> Product | None:
        async with self.session_factory() as session:
            record = await session.get(ProductModel, product_id)
            return _to_product(record) if record else None

    async def list_all(self) -> list[Product]:
        async with self.session_factory() as session:
            records = await session.scalars(select(ProductModel).order_by(ProductModel.id))
            return [_to_product(record) for record in records]

    async def delete_many(self, product_ids: list[str]) -> None:
        async with self.session_factory() as session, session.begin():
            result = await session.scalars(
                select(ProductModel).where(ProductModel.id.in_(product_ids))
                .order_by(ProductModel.id).with_for_update()
            )
            records = result.all()
            if {record.id for record in records} != set(product_ids):
                raise KeyError("Selected product no longer exists")
            for record in records:
                session.add(DeletedProductModel(product_id=record.id))
                await session.delete(record)

    async def seed(self, product: Product) -> None:
        async with self.session_factory() as session, session.begin():
            existing = await session.get(ProductModel, product.id, with_for_update=True)
            if existing is None and await session.get(DeletedProductModel, product.id) is None:
                session.add(_product_record(product, None, datetime.now(timezone.utc)))

    async def list_enabled(self) -> list[Product]:
        async with self.session_factory() as session:
            result = await session.execute(
                select(ProductModel).where(ProductModel.enabled.is_(True)).order_by(ProductModel.id)
            )
            return [_to_product(record) for record in result.scalars()]

    async def create(self, product: Product) -> None:
        try:
            async with self.session_factory() as session, session.begin():
                session.add(_product_record(product, None, datetime.now(timezone.utc)))
        except IntegrityError as exc:
            if "uq_products_store_market_sku" in str(exc.orig) or (
                "UNIQUE constraint failed" in str(exc.orig) and "products.store_code" in str(exc.orig)
            ):
                raise DuplicateProductError("该店铺与站点已存在此 SKU") from exc
            raise

    async def save(self, product: Product) -> None:
        now = datetime.now(timezone.utc)
        async with self.session_factory() as session:
            async with session.begin():
                existing = await session.get(ProductModel, product.id)
                record = _product_record(product, existing, now)
                await session.merge(record)


class SqlAlchemyScanRepository:
    async def screenshot_paths(self, filenames: set[str]) -> list[str]:
        # 同一扫描的整页与 ROI 共用路径也算两次引用。
        paths = union_all(select(ScanRunModel.full_screenshot_path.label("path")),
                          select(ScanRunModel.roi_screenshot_path.label("path"))).subquery()
        matches = []
        async with self.session_factory() as session:
            for criterion in filename_filters(paths.c.path, filenames):
                matches.extend(await session.scalars(select(paths.c.path).where(criterion)))
        return matches

    async def get(self, scan_id: str) -> Scan | None:
        async with self.session_factory() as session:
            record = await session.get(ScanRunModel, scan_id)
            return _to_scan(record) if record else None

    async def list_for_product(self, product_id: str) -> list[Scan]:
        async with self.session_factory() as session:
            rows = await session.scalars(select(ScanRunModel).where(
                ScanRunModel.product_id == product_id
            ).order_by(ScanRunModel.finished_at.desc(), ScanRunModel.id.desc()))
            return [_to_scan(row) for row in rows]

    async def latest_for_products(self, product_ids: list[str], *, reliable_only: bool = False) -> dict[str, Scan]:
        if not product_ids:
            return {}
        table = ScanRunModel
        rank = func.row_number().over(
            partition_by=table.product_id, order_by=(table.finished_at.desc(), table.id.desc())
        )
        query = select(table.id, rank.label("position")).where(table.product_id.in_(product_ids))
        if reliable_only:
            query = query.where(table.status.in_([ProductScanStatus.HEALTHY.value, ProductScanStatus.INVENTORY_RISK.value]))
        ranked = query.subquery()
        async with self.session_factory() as session:
            rows = await session.scalars(select(table).join(ranked, table.id == ranked.c.id).where(ranked.c.position == 1))
            return {row.product_id: _to_scan(row) for row in rows}

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self.session_factory = session_factory

    async def add(self, scan: Scan) -> None:
        async with self.session_factory() as session:
            async with session.begin():
                await session.merge(_scan_record(scan))

    async def latest_for(self, product_id: str) -> Scan | None:
        async with self.session_factory() as session:
            result = await session.execute(
                select(ScanRunModel)
                .where(ScanRunModel.product_id == product_id)
                .order_by(desc(ScanRunModel.started_at))
                .limit(1)
            )
            record = result.scalar_one_or_none()
            return _to_scan(record) if record else None

    async def list_all(self) -> list[Scan]:
        async with self.session_factory() as session:
            result = await session.execute(select(ScanRunModel).order_by(ScanRunModel.started_at.desc()))
            return [_to_scan(record) for record in result.scalars()]


class SqlAlchemyAlertRepository:
    async def evidence_transitions(self) -> list[dict]:
        table = AlertTransitionModel
        async with self.session_factory() as session:
            rows = await session.execute(select(
                table.alert_id, table.from_status, table.to_status, table.scan_id, table.created_at,
            ).order_by(table.id))
            return [dict(row) for row in rows.mappings()]

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self.session_factory = session_factory

    async def find_active_inventory_alert(self, product_id: str) -> Alert | None:
        async with self.session_factory() as session:
            result = await session.execute(
                select(AlertModel)
                .where(
                    AlertModel.product_id == product_id,
                    AlertModel.type == AlertType.PRODUCT_ADD_TO_CART_MISSING.value,
                    AlertModel.status.not_in(_TERMINAL_ALERT_STATUSES),
                )
                .order_by(AlertModel.updated_at.desc())
                .limit(1)
            )
            record = result.scalar_one_or_none()
            return _to_alert(record) if record else None

    async def save(self, alert: Alert) -> None:
        now = datetime.now(timezone.utc)
        async with self.session_factory() as session:
            async with session.begin():
                existing = await session.get(AlertModel, alert.id)
                record = await session.merge(_alert_record(alert, existing, now))
                await session.flush()
                await session.refresh(record, attribute_names=["created_at", "updated_at"])
                created_at, updated_at = _as_utc(record.created_at), _as_utc(record.updated_at)
        alert.created_at, alert.updated_at = created_at, updated_at

    async def get(self, alert_id: str) -> Alert | None:
        async with self.session_factory() as session:
            record = await session.get(AlertModel, alert_id)
            return _to_alert(record) if record else None

    async def list_all(self) -> list[Alert]:
        async with self.session_factory() as session:
            result = await session.execute(select(AlertModel).order_by(AlertModel.updated_at.desc()))
            return [_to_alert(record) for record in result.scalars()]

    async def list_archivable(self, *, before: datetime) -> list[Alert]:
        async with self.session_factory() as session:
            records = await session.scalars(select(AlertModel).where(
                AlertModel.status.in_(_TERMINAL_ALERT_STATUSES),
                AlertModel.updated_at < _as_utc(before),
            ))
            return [_to_alert(record) for record in records]

    async def archive(self, alerts: list[Alert], *, reason: str) -> int:
        if not alerts:
            return 0
        candidates = {alert.id: alert for alert in alerts}
        now = datetime.now(timezone.utc)
        async with self.session_factory() as session, session.begin():
            # 定时任务和手动触发可能并发，锁定并复核主表，避免移动已重新打开或更新的告警。
            result = await session.scalars(
                select(AlertModel).where(AlertModel.id.in_(candidates)).order_by(AlertModel.id).with_for_update()
            )
            records = [
                record for record in result
                if record.id in candidates and record.status in _TERMINAL_ALERT_STATUSES
                and _to_alert(record) == candidates[record.id]
            ]
            for record in records:
                # 原告警 ID 可以复用，每轮都需要独立保存一条历史。
                session.add(AlertArchiveModel(
                    alert_id=record.id, type=record.type, status=record.status,
                    product_id=record.product_id, failure_count=record.failure_count,
                    operator_note=record.operator_note, metadata_json=record.metadata_json,
                    created_at=record.created_at, updated_at=record.updated_at,
                    archived_at=now, archive_reason=reason,
                ))
            # 先验证快照能写入，再在同一事务中移除主表行。
            await session.flush()
            for record in records:
                await session.delete(record)
        return len(records)

    async def list_archived(self, *, limit: int | None = 100) -> list[AlertArchive]:
        async with self.session_factory() as session:
            records = await session.scalars(
                select(AlertArchiveModel)
                .order_by(AlertArchiveModel.archived_at.desc(), AlertArchiveModel.id.desc())
                .limit(None if limit is None else max(0, limit))
            )
            return [_to_archive(record) for record in records]

    async def delete(self, alert_ids: list[str]) -> int:
        if not alert_ids:
            return 0
        async with self.session_factory() as session, session.begin():
            selected_ids = set(alert_ids)
            result = await session.scalars(
                select(AlertModel).where(AlertModel.id.in_(selected_ids)).order_by(AlertModel.id).with_for_update()
            )
            records = [record for record in result if record.id in selected_ids]
            for record in records:
                await session.delete(record)
        return len(records)

    async def record_transition(self, alert, *, from_status, reason, operator, scan_id=None) -> None:
        async with self.session_factory() as session:
            async with session.begin():
                session.add(AlertTransitionModel(
                    alert_id=alert.id,
                    from_status=from_status,
                    to_status=alert.status.value,
                    scan_id=scan_id,
                    reason=reason,
                    operator=operator,
                    created_at=datetime.now(timezone.utc),
                ))


def _product_record(product: Product, existing: ProductModel | None, now: datetime) -> ProductModel:
    return ProductModel(
        id=product.id,
        country=product.country,
        platform=product.platform,
        sku=product.sku,
        store_code=product.store_code,
        asin=product.asin,
        added_by=product.added_by,
        url=product.url,
        page_type=product.page_type,
        roi_profile_id=product.roi_profile_id,
        name=product.name,
        enabled=product.enabled,
        status=product.status.value,
        created_at=existing.created_at if existing else now,
        updated_at=now,
    )


def _scan_record(scan: Scan) -> ScanRunModel:
    observation = scan.observation
    return ScanRunModel(
        id=scan.id,
        product_id=scan.product_id,
        status=scan.status.value,
        started_at=scan.started_at,
        finished_at=scan.finished_at,
        ocr_text=observation.ocr_text,
        matched_phrase=observation.matched_phrase,
        ocr_confidence=observation.confidence,
        error_code=observation.error_code,
        error_message=observation.error_message,
        full_screenshot_path=observation.full_screenshot_path,
        roi_screenshot_path=observation.roi_screenshot_path,
        cookie_summary=observation.cookie_summary,
    )


def _alert_record(alert: Alert, existing: AlertModel | None, now: datetime) -> AlertModel:
    return AlertModel(
        id=alert.id,
        type=alert.type.value,
        status=alert.status.value,
        product_id=alert.product_id,
        failure_count=alert.failure_count,
        operator_note=alert.operator_note,
        metadata_json=alert.metadata,
        created_at=existing.created_at if existing else now,
        updated_at=now,
    )


def _to_product(record: ProductModel) -> Product:
    return Product(
        id=record.id,
        country=record.country,
        platform=record.platform,
        sku=record.sku,
        store_code=record.store_code,
        asin=record.asin,
        added_by=record.added_by,
        url=record.url,
        page_type=record.page_type,
        roi_profile_id=record.roi_profile_id,
        name=record.name,
        enabled=record.enabled,
        status=ProductScanStatus(record.status),
    )


def _to_scan(record: ScanRunModel) -> Scan:
    observation = ScanObservation(
        status=ProductScanStatus(record.status),
        ocr_text=record.ocr_text,
        matched_phrase=record.matched_phrase,
        confidence=record.ocr_confidence,
        error_code=record.error_code,
        error_message=record.error_message,
        started_at=record.started_at,
        finished_at=record.finished_at,
        full_screenshot_path=record.full_screenshot_path,
        roi_screenshot_path=record.roi_screenshot_path,
        cookie_summary=list(record.cookie_summary or []),
    )
    return Scan(
        id=record.id,
        product_id=record.product_id,
        status=ProductScanStatus(record.status),
        observation=observation,
        started_at=record.started_at,
        finished_at=record.finished_at,
    )


def _to_alert(record: AlertModel) -> Alert:
    return Alert(
        id=record.id,
        type=AlertType(record.type),
        status=AlertStatus(record.status),
        product_id=record.product_id,
        failure_count=record.failure_count,
        operator_note=record.operator_note,
        metadata=dict(record.metadata_json or {}),
        created_at=_as_utc(record.created_at),
        updated_at=_as_utc(record.updated_at),
    )


def _to_archive(record: AlertArchiveModel) -> AlertArchive:
    return AlertArchive(
        id=record.id, alert_id=record.alert_id, type=AlertType(record.type),
        status=AlertStatus(record.status), product_id=record.product_id,
        failure_count=record.failure_count, operator_note=record.operator_note,
        metadata=dict(record.metadata_json or {}), created_at=_as_utc(record.created_at),
        updated_at=_as_utc(record.updated_at), archived_at=_as_utc(record.archived_at),
        archive_reason=record.archive_reason,
    )


def _as_utc(value: datetime) -> datetime:
    # MySQL 的 DATETIME 不携带时区，已有时间戳按 UTC 写入。
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
