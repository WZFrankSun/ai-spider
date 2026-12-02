from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.monitoring.application.ports import ProductRepository
from app.monitoring.application.scan_product import ScanInProgressError, ScanProduct
from app.monitoring.domain.policies import supports_live_scan
from app.monitoring.domain.models import Product, ProductScanStatus
from app.monitoring.domain.scan_batches import ScanBatchItem

ProgressCallback = Callable[[ScanBatchItem], Awaitable[None]]


@dataclass
class ScanBatchSummary:
    started_at: datetime
    finished_at: datetime
    total: int
    healthy: int = 0
    inventory_risk: int = 0
    technical_failure: int = 0
    failed_product_ids: list[str] = field(default_factory=list)


class HourlyScanRunner:
    def __init__(
        self,
        products: ProductRepository,
        scan_product: ScanProduct,
        *,
        max_concurrency: int = 3,
        live_only: bool = False,
        per_product_timeout_seconds: float = 120.0,
    ):
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be at least 1")
        if per_product_timeout_seconds <= 0:
            raise ValueError("per_product_timeout_seconds must be positive")
        self.live_only = live_only
        self.products = products
        self.scan_product = scan_product
        self.max_concurrency = max_concurrency
        self.per_product_timeout_seconds = per_product_timeout_seconds

    async def select_products(self, product_ids: list[str] | None = None) -> list[Product]:
        enabled_products = await self.products.list_enabled()
        if self.live_only:
            enabled_products = [product for product in enabled_products if supports_live_scan(product)]
        if product_ids is None:
            return enabled_products
        available = {product.id: product for product in enabled_products if supports_live_scan(product)}
        if not product_ids or len(set(product_ids)) != len(product_ids):
            raise ValueError("请选择至少一个商品，商品 ID 不能重复")
        for product_id in product_ids:
            if product_id not in available:
                raise ValueError(f"商品不存在、已停用或暂不支持扫描：{product_id}")
        return [available[product_id] for product_id in product_ids]

    async def run_once(
        self,
        *,
        product_ids: list[str] | None = None,
        selected_products: list[Product] | None = None,
        on_product_finished: ProgressCallback | None = None,
    ) -> ScanBatchSummary:
        started_at = datetime.now(timezone.utc)
        enabled_products = (
            await self.select_products(product_ids) if selected_products is None else selected_products
        )
        semaphore = asyncio.Semaphore(self.max_concurrency)

        async def run_one(product: Product):
            async with semaphore:
                try:
                    if isinstance(self.scan_product, ScanProduct):
                        result = await self.scan_product.execute(product.id, timeout_seconds=self.per_product_timeout_seconds)
                    else:
                        result = await asyncio.wait_for(self.scan_product.execute(product.id),
                                                        timeout=self.per_product_timeout_seconds)
                    item = ScanBatchItem(
                        product.id, result.observation.status, datetime.now(timezone.utc),
                        result.observation.error_code, result.observation.error_message,
                        result.scan.id if on_product_finished is not None else None,
                    )
                except ScanInProgressError:
                    # 同一商品可能正由页面复查，不能覆盖它的运行状态。
                    item = self.failed_item(product.id, "SCAN_IN_PROGRESS", "商品正在扫描或复查")
                except asyncio.TimeoutError:
                    if on_product_finished is None:
                        await self._mark_technical_failure(product)
                    item = self.failed_item(product.id, "SCAN_TIMEOUT", "商品扫描超时")
                except Exception:
                    item = self.failed_item(product.id, "INTERNAL_ERROR", "商品扫描失败")
                    if on_product_finished is None:
                        await self._mark_technical_failure(product)
                if on_product_finished is not None:
                    await on_product_finished(item)
                return item

        # 写入进度失败时要等同批其他协程退出，避免批次结束后继续写入。
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(run_one(product)) for product in enabled_products]
        results = [task.result() for task in tasks]
        summary = ScanBatchSummary(
            started_at=started_at,
            finished_at=datetime.now(timezone.utc),
            total=len(enabled_products),
        )
        for item in results:
            if item.status == ProductScanStatus.HEALTHY:
                summary.healthy += 1
            elif item.status == ProductScanStatus.INVENTORY_RISK:
                summary.inventory_risk += 1
            else:
                summary.technical_failure += 1
                summary.failed_product_ids.append(item.product_id)
        return summary

    @staticmethod
    def failed_item(product_id: str, code: str, message: str) -> ScanBatchItem:
        return ScanBatchItem(
            product_id, ProductScanStatus.TECHNICAL_FAILURE, datetime.now(timezone.utc), code, message,
        )

    async def _mark_technical_failure(self, product: Product) -> None:
        product.status = ProductScanStatus.TECHNICAL_FAILURE
        await self.products.save(product)
