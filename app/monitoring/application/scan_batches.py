import asyncio
import logging
from datetime import datetime, timezone
from uuid import uuid4

from app.monitoring.application.ports import ScanBatchRepository
from app.monitoring.application.scheduled_scan import HourlyScanRunner
from app.monitoring.domain.models import Product
from app.monitoring.domain.policies import supports_live_scan
from app.monitoring.domain.scan_batches import ScanBatch, ScanBatchItem

logger = logging.getLogger(__name__)


class ScanBatchRunningError(RuntimeError):
    pass


class ScanBatches:
    def __init__(self, repository: ScanBatchRepository, runner: HourlyScanRunner):
        self.repository = repository
        self.runner = runner
        self._start_lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._stopping = False

    async def start(self, *, product_ids: list[str] | None = None, requested_by: str = "",
                    enqueue_if_busy: bool = False) -> ScanBatch:
        async with self._start_lock:
            active = await self.active_batches()
            busy = bool(active) or self._task is not None
            if self._stopping or (busy and not enqueue_if_busy):
                raise ScanBatchRunningError("已有扫描批次在运行")
            products = await self.runner.select_products(product_ids)
            ids = [product.id for product in products]
            if not ids and enqueue_if_busy:
                raise ValueError("没有可扫描的商品")
            reserved = {id for row in active for id in (row.requested_product_ids or ())}
            if reserved.intersection(ids):
                raise ScanBatchRunningError("所选商品已在运行中或等待中的批次里")
            now = datetime.now(timezone.utc)
            batch = ScanBatch(uuid4().hex, len(products), now, requested_by,
                              status="queued" if busy else "running", queued_at=now if busy else None,
                              requested_product_ids=ids)
            await self.repository.create(batch)
            if self._task is None:
                self._task = asyncio.create_task(self._drain(None if busy else (batch.id, products)))
            return batch

    async def active_batches(self) -> list[ScanBatch]:
        current_id = await self.repository.running_id()
        current = await self.repository.get(current_id, item_limit=0) if current_id else None
        running = [current[0]] if current and current[0].status == "running" else []
        return running + await self.repository.list_pending()

    async def get(self, task_id: str, *, item_limit: int | None = 200):
        return await self.repository.get(task_id, item_limit=item_limit)

    async def running_id(self) -> str | None:
        return await self.repository.running_id()

    async def recover_interrupted(self) -> None:
        await self.repository.recover_interrupted(datetime.now(timezone.utc), "服务重启中断扫描批次")

    async def resume_pending(self) -> None:
        async with self._start_lock:
            if self._task is None and not self._stopping and await self.repository.list_pending():
                self._task = asyncio.create_task(self._drain())

    async def stop(self) -> None:
        async with self._start_lock:
            self._stopping = True
            task = self._task
        try:
            if task is not None:
                # 给正在进行的扫描最多 60 秒收尾，关闭期间不领取后续批次。
                await asyncio.wait_for(asyncio.shield(task), timeout=60)
        except TimeoutError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        finally:
            self._stopping = False

    async def _drain(self, initial: tuple[str, list[Product]] | None = None) -> None:
        try:
            if initial:
                await self._run(*initial)
            while not self._stopping:
                try:
                    async with self._start_lock:
                        if self._stopping:
                            return
                        batch = await self.repository.claim_next(datetime.now(timezone.utc))
                        if batch is None:
                            self._task = None
                            return
                except Exception:
                    logger.exception("Could not claim next scan batch")
                    # 等待数据库短暂故障恢复，避免紧循环重复访问。
                    await asyncio.sleep(2)
                    continue
                await self._run(batch.id, None, batch.requested_product_ids or [])
        finally:
            if self._task is asyncio.current_task():
                self._task = None

    async def _run(self, task_id: str, products: list[Product] | None, requested_ids: list[str] | None = None) -> None:
        async def record(item: ScanBatchItem) -> None:
            await self.repository.record_product_result(task_id, item)

        message = None
        try:
            if products is None:
                available = {product.id: product for product in await self.runner.products.list_enabled()
                             if supports_live_scan(product)}
                products = []
                for id in requested_ids or []:
                    if id in available:
                        products.append(available[id])
                    else:
                        await record(self.runner.failed_item(id, "PRODUCT_UNAVAILABLE", "商品已删除、停用或暂不支持扫描"))
            await self.runner.run_once(selected_products=products, on_product_finished=record)
        except asyncio.CancelledError:
            message = "服务关闭中断扫描批次"
            raise
        except Exception:
            logger.exception("Scan batch failed: %s", task_id)
            message = "扫描批次执行失败"
        finally:
            finished_at = datetime.now(timezone.utc)
            while True:
                try:
                    await self.repository.finish(task_id, finished_at, message)
                    break
                except Exception:
                    logger.exception("Could not finalize scan batch: %s", task_id)
                    if self._stopping:
                        break
                    # 前批状态未提交时等待重试，避免推进队列造成重复执行。
                    await asyncio.sleep(2)
