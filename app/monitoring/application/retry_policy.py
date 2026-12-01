from __future__ import annotations

import asyncio
import logging
from contextvars import ContextVar
from time import monotonic

from app.monitoring.application.ports import Scanner, ScanTarget
from app.monitoring.domain.models import ProductScanStatus, ScanObservation


logger = logging.getLogger(__name__)
scan_task_id: ContextVar[str | None] = ContextVar("scan_task_id", default=None)


async def scan_with_retry(
    scanner: Scanner,
    target: ScanTarget,
    attempts: int = 3,
    backoff_seconds: float = 0.0,
) -> ScanObservation:
    """Retry technical failures within one scan cycle.

    A valid inventory result is returned immediately. Exceptions are retried
    for the same reason as technical observations, then re-raised after the
    final attempt so the application layer can record the failure.
    """
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    if backoff_seconds < 0:
        raise ValueError("backoff_seconds cannot be negative")

    started = monotonic()
    attempt = 0

    def report(event, code=None, *, exc_info=False):
        level = logging.INFO if event == "scan_recovered" else logging.WARNING
        logger.log(level, event, exc_info=exc_info, extra={
            "event": event, "product_id": target.id, "task_id": scan_task_id.get(),
            "attempts": attempt, "error_code": code, "elapsed_ms": int((monotonic() - started) * 1000),
        })

    try:
        for attempt in range(1, attempts + 1):
            try:
                observation = await scanner.scan(target)
            except Exception:
                if attempt == attempts:
                    report("scan_failed", "SCANNER_EXCEPTION", exc_info=True)
                    raise
                report("scan_retry", "SCANNER_EXCEPTION")
                await _backoff(backoff_seconds)
                continue

            if observation.status != ProductScanStatus.TECHNICAL_FAILURE:
                if attempt > 1:
                    report("scan_recovered")
                return observation
            if observation.error_code == "READY_SELECTOR_MISSING" or attempt == attempts:
                report("scan_failed", observation.error_code)
                return observation
            report("scan_retry", observation.error_code)
            await _backoff(backoff_seconds)
    except asyncio.CancelledError:
        report("scan_failed", "SCAN_INTERRUPTED")
        raise

    raise AssertionError("retry loop completed without an observation")


async def _backoff(seconds: float) -> None:
    if seconds:
        await asyncio.sleep(seconds)
