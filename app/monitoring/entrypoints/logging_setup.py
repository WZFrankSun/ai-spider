from __future__ import annotations

import json
import logging
import re
import sys
import time
import traceback
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from stat import S_ISREG


_TOKEN = re.compile(r"[A-Za-z0-9._-]{1,160}")
_BACKUP = re.compile(r"service\.log\.[1-7]")
_FIELDS = ("task_id", "product_id", "error_code", "stage", "mode", "attempts", "pid",
           "total", "finished_count", "healthy", "inventory_risk", "technical_failure", "elapsed_ms")
_LEGACY = {
    "Unhandled API error: %s %s": ("api_error", None),
    "alert transition write failed: %s": ("alert_transition_write_failed", None),
    "alert archive cycle failed": ("alert_archive_failed", None),
    "artifact cleanup failed for %s": ("artifact_cleanup_failed", None),
    "artifact cleanup cycle failed": ("artifact_cleanup_failed", None),
    "artifact indexing failed for product %s": ("artifact_indexing_failed", "product_id"),
    "Cannot publish delivery diagnostics for %s": ("delivery_diagnostics_failed", None),
    "daily monitoring maintenance cycle failed": ("daily_maintenance_failed", None),
    "history cleanup transaction failed": ("history_cleanup_failed", None),
    "Could not claim next scan batch": ("batch_claim_failed", None),
    "Scan batch failed: %s": ("batch_execution_failed", "task_id"),
    "Could not finalize scan batch: %s": ("batch_finalize_failed", "task_id"),
}


def _safe(value):
    if type(value) is int or (isinstance(value, str) and _TOKEN.fullmatch(value)):
        return value
    return None


class ServiceLogFormatter(logging.Formatter):
    def format(self, record):
        source = record.msg if isinstance(record.msg, str) else ""
        legacy_event, legacy_field = _LEGACY.get(source, ("exception" if record.exc_info else "service_message", None))
        data = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "module": _safe(record.name) or "service",
            "event": _safe(getattr(record, "event", None)) or legacy_event,
        }
        for field in _FIELDS:
            value = _safe(getattr(record, field, None))
            if value is not None:
                data[field] = value
        if legacy_field and isinstance(record.args, tuple) and record.args:
            value = _safe(record.args[0])
            if value is not None:
                data[legacy_field] = value
        if record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]
            data["exception"] = type(exc).__name__
            driver = getattr(exc, "orig", exc)
            args = getattr(driver, "args", ())
            if args and type(args[0]) is int:
                data["driver_code"] = args[0]
            # 异常文本和源码行可能内嵌连接串、SQL 参数或请求数据。
            data["frames"] = [
                {"file": Path(frame.filename).name, "line": frame.lineno, "function": frame.name}
                for frame in traceback.extract_tb(record.exc_info[2], limit=-16)
            ]
        return json.dumps(data, ensure_ascii=True)


def log_event(logger, level: int, event: str, *, exc_info=False, **fields):
    logger.log(level, event, extra={"event": event, **fields}, exc_info=exc_info)


class ServiceFileHandler(RotatingFileHandler):
    def __init__(self, path, console, now):
        self.console = console
        self.now = now
        self.last_checked_day = None
        self.file_warning = False
        self._verify_targets(path)
        super().__init__(path, maxBytes=10 * 1024 * 1024, backupCount=7, encoding="utf-8")
        self._prune()

    @staticmethod
    def _verify_targets(path):
        for target in [path, *(path.with_name(f"{path.name}.{i}") for i in range(1, 8))]:
            try:
                regular = S_ISREG(target.lstat().st_mode)
            except FileNotFoundError:
                continue
            if not regular:
                raise OSError("unsafe service log target")

    def _prune(self):
        now = self.now()
        self.last_checked_day = int(now // 86400)
        try:
            for candidate in Path(self.baseFilename).parent.iterdir():
                if not _BACKUP.fullmatch(candidate.name):
                    continue
                try:
                    info = candidate.lstat()
                    if S_ISREG(info.st_mode) and info.st_mtime <= now - 7 * 86400:
                        candidate.unlink()
                except FileNotFoundError:
                    continue
        except OSError:
            self._warn("log_retention_failed")

    def emit(self, record):
        if int(self.now() // 86400) != self.last_checked_day:
            self._prune()
        super().emit(record)

    def doRollover(self):
        self._verify_targets(Path(self.baseFilename))
        super().doRollover()

    def handleError(self, record):
        # 默认 handleError 会输出原始消息和参数，文件降级时也沿用安全格式。
        self._warn("log_write_failed")

    def _warn(self, event):
        if not self.file_warning:
            self.file_warning = True
            _console_warning(self.console, event)


def _console_warning(console, event):
    record = logging.LogRecord("app.logging", logging.WARNING, __file__, 0, event, (), None)
    record.event = event
    console.handle(record)


class ServiceConsoleHandler(logging.StreamHandler):
    def handleError(self, record):
        # 终端管道关闭时，标准库的错误回退同样可能打印未脱敏参数。
        return


def configure_service_logging(log_dir: Path, level: str, *, stream=None, now=time.time) -> None:
    console = ServiceConsoleHandler(sys.stderr if stream is None else stream)
    formatter = ServiceLogFormatter()
    console.setFormatter(formatter)
    handlers = [console]
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        file = ServiceFileHandler(log_dir / "service.log", console, now)
        file.setFormatter(formatter)
        handlers.append(file)
    except OSError:
        _console_warning(console, "log_file_unavailable")
    previous = set()
    for name in ("app", "uvicorn"):
        logger = logging.getLogger(name)
        previous.update(logger.handlers)
        logger.handlers = handlers[:]
        logger.setLevel(level)
        logger.propagate = False
    for handler in previous:
        if getattr(handler, "_monitoring_log_handler", False):
            handler.close()
    for handler in handlers:
        handler._monitoring_log_handler = True
