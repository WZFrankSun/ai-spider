import asyncio
import logging
from datetime import datetime, timezone
from uuid import uuid4

from app.monitoring.application.ports import ScanBatchRepository
from app.monitoring.application.retry_policy import scan_task_id
from app.monitoring.application.scan_product import ScanInProgressError
from app.monitoring.application.scheduled_scan import HourlyScanRunner
from app.monitoring.domain.models import Product
from app.monitoring.domain.policies import supports_live_scan
from app.monitoring.domain.scan_batches import ScanBatch, ScanBatchItem

logger = logging.getLogger(__name__)


class ScanBatchRunningError(RuntimeError):
    def __init__(self, message, product_ids=()):
        super().__init__(message)
        self.product_ids = sorted(product_ids)


class ScanBatches:
    def __init__(self, repository: ScanBatchRepository, runner: HourlyScanRunner):
        self.repository = repository
        self.runner = runner
        self.coordinator = getattr(getattr(runner, "scan_product", None), "coordinator", None)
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
            # 等待中的商品也纳入冲突检查，避免同一商品被多个已接受的批次重复处理。
            reserved = {id for row in active for id in (row.requested_product_ids or ())}
            conflicts = reserved.intersection(ids)
            if conflicts:
                raise ScanBatchRunningError("所选商品已在运行中或等待中的批次里", conflicts)
            now = datetime.now(timezone.utc)
            batch = ScanBatch(uuid4().hex, len(products), now, requested_by,
                              status="queued" if busy else "running", queued_at=now if busy else None,
                              requested_product_ids=ids)
            if self.coordinator:
                try:
                    # 与单扫及复查共用预约，避免从另一个入口绕过批次检查。
                    self.coordinator.reserve(batch.id, ids)
                except ScanInProgressError as exc:
                    raise ScanBatchRunningError("所选商品正在扫描或复查", [exc.product_id]) from exc
            try:
                await self.repository.create(batch)
            except BaseException:
                if self.coordinator:
                    self.coordinator.release_batch(batch.id)
                raise
            if busy:
                self._log_batch("batch_queued", batch)
            if self._task is None:
                self._task = asyncio.create_task(self._drain(None if busy else (batch, products)))
            return batch

    async def active_batches(self) -> list[ScanBatch]:
        current_id = await self.repository.running_id()
        current = await self.repository.get(current_id, item_limit=0) if current_id else None
        running = [current[0]] if current and current[0].status == "running" else []
        return running + await self.repository.list_pending()

    async def get(self, task_id: str, *, item_limit: int | None = 200):
        return await self.repository.get(task_id, item_limit=item_limit)

    async def recent_for(self, requested_by: str, *, limit: int = 10):
        return await self.repository.recent_for(requested_by, limit=limit)

    async def running_id(self) -> str | None:
        return await self.repository.running_id()

    async def recover_interrupted(self) -> None:
        try:
            current_id = await self.repository.running_id()
        except Exception:
            logger.exception("batch_recovery_summary_unavailable", extra={"event": "batch_recovery_summary_unavailable"})
            current_id = None
        await self.repository.recover_interrupted(datetime.now(timezone.utc), "服务重启中断扫描批次")
        if current_id:
            await self._log_finished("batch_interrupted", current_id)

    async def resume_pending(self) -> None:
        async with self._start_lock:
            if self._task is not None or self._stopping:
                return
            pending = await self.repository.list_pending()
            if self.coordinator:
                for batch in pending:
                    self.coordinator.reserve(batch.id, batch.requested_product_ids or [])
            if pending:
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

    async def _drain(self, initial: tuple[ScanBatch, list[Product]] | None = None) -> None:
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
                            # 持有提交锁时清除队列任务引用，让下一次提交能启动队列。
                            self._task = None
                            return
                except Exception:
                    logger.exception("Could not claim next scan batch")
                    # 等待数据库短暂故障恢复，避免紧循环重复访问。
                    await asyncio.sleep(2)
                    continue
                await self._run(batch, None)
        finally:
            if self._task is asyncio.current_task():
                self._task = None

    async def _run(self, batch: ScanBatch, products: list[Product] | None) -> None:
        task_id = batch.id
        self._log_batch("batch_started", batch)

        async def record(item: ScanBatchItem) -> None:
            await self.repository.record_product_result(task_id, item)

        message = None
        interrupted = False
        token = scan_task_id.set(task_id)
        try:
            if products is None:
                available = {product.id: product for product in await self.runner.products.list_enabled()
                             if supports_live_scan(product)}
                products = []
                for id in batch.requested_product_ids or []:
                    if id in available:
                        products.append(available[id])
                    else:
                        await record(self.runner.failed_item(id, "PRODUCT_UNAVAILABLE", "商品已删除、停用或暂不支持扫描"))
            await self.runner.run_once(selected_products=products, on_product_finished=record)
        except asyncio.CancelledError:
            interrupted = True
            message = "服务关闭中断扫描批次"
            raise
        except Exception:
            logger.exception("Scan batch failed: %s", task_id)
            message = "扫描批次执行失败"
        finally:
            scan_task_id.reset(token)
            finished_at = datetime.now(timezone.utc)
            while True:
                try:
                    await self.repository.finish(task_id, finished_at, message)
                except Exception:
                    logger.exception("Could not finalize scan batch: %s", task_id)
                    if self._stopping:
                        break
                    # 前批状态未提交时等待重试，避免推进队列造成重复执行。
                    await asyncio.sleep(2)
                else:
                    if self.coordinator:
                        self.coordinator.release_batch(task_id)
                    event = "batch_interrupted" if interrupted else "batch_failed" if message else "batch_finished"
                    await self._log_finished(event, task_id)
                    break

    async def _log_finished(self, event: str, task_id: str) -> None:
        # 计数来自已提交的批次；日志摘要读取失败不影响已结束的批次。
        try:
            result = await self.repository.get(task_id, item_limit=0)
        except Exception:
            logger.exception("batch_summary_unavailable", extra={"event": "batch_summary_unavailable", "task_id": task_id})
            result = None
        if result and result[0].finished_at is not None:
            self._log_batch(event, result[0])
        elif not result:
            logger.log(logging.INFO if event == "batch_finished" else logging.WARNING, event,
                       extra={"event": event, "task_id": task_id})

    @staticmethod
    def _log_batch(event: str, batch: ScanBatch) -> None:
        duration = None
        if batch.finished_at:
            duration = int((batch.finished_at - batch.started_at).total_seconds() * 1000)
        level = logging.WARNING if event in {"batch_failed", "batch_interrupted"} else logging.INFO
        logger.log(level, event, extra={
            "event": event, "task_id": batch.id, "total": batch.total, "finished_count": batch.finished_count,
            "healthy": batch.healthy, "inventory_risk": batch.inventory_risk, "elapsed_ms": duration,
            "technical_failure": batch.technical_failure, "error_code": batch.error_code,
        })
