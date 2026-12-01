import asyncio
import logging
from datetime import datetime, timezone
from uuid import uuid4

from app.monitoring.application.ports import ScanBatchRepository
from app.monitoring.application.scheduled_scan import HourlyScanRunner
from app.monitoring.domain.models import Product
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

    async def start(self, *, product_ids: list[str] | None = None, requested_by: str = "") -> ScanBatch:
        async with self._start_lock:
            if (self._task is not None and not self._task.done()) or await self.repository.has_running():
                raise ScanBatchRunningError("已有扫描批次在运行")
            products = await self.runner.select_products(product_ids)
            batch = ScanBatch(uuid4().hex, len(products), datetime.now(timezone.utc), requested_by)
            await self.repository.create(batch)
            self._task = asyncio.create_task(self._run(batch.id, products))
            return batch

    async def get(self, task_id: str, *, item_limit: int | None = 200):
        return await self.repository.get(task_id, item_limit=item_limit)

    async def running_id(self) -> str | None:
        return await self.repository.running_id()

    async def recover_interrupted(self) -> None:
        await self.repository.recover_interrupted(datetime.now(timezone.utc), "服务重启中断扫描批次")

    async def stop(self) -> None:
        task = self._task
        if task is None:
            return
        try:
            # 给正在进行的扫描最多 60 秒收尾，避免关闭浏览器时批次仍在执行。
            await asyncio.wait_for(asyncio.shield(task), timeout=60)
        except TimeoutError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _run(self, task_id: str, products: list[Product]) -> None:
        async def record(item: ScanBatchItem) -> None:
            await self.repository.record_product_result(task_id, item)

        message = None
        try:
            await self.runner.run_once(selected_products=products, on_product_finished=record)
        except asyncio.CancelledError:
            message = "服务关闭中断扫描批次"
            raise
        except Exception:
            logger.exception("Scan batch failed: %s", task_id)
            message = "扫描批次执行失败"
        finally:
            try:
                await self.repository.finish(task_id, datetime.now(timezone.utc), message)
            except Exception:
                logger.exception("Could not finalize scan batch: %s", task_id)
