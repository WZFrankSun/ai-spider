"""Delivery screenshots are eligible only after their scan has been persisted."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from PIL import Image

logger = logging.getLogger(__name__)
_FILENAMES = frozenset({
    "delivery_before.png", "delivery_input_missing.png", "delivery_dialog.png",
    "delivery_after_submit.png", "delivery_failed.png",
})
_MARKER = "persisted.json"
_round = ContextVar("delivery_diagnostic_round", default=None)


def _linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _key(product_id: str) -> str:
    return hashlib.sha256(product_id.encode()).hexdigest()


@dataclass
class DiagnosticReport:
    candidate_count: int = 0
    candidate_bytes: int = 0
    deleted_count: int = 0
    protected_count: int = 0
    review_count: int = 0
    failed_count: int = 0


class _Round:
    def __init__(self):
        self.attempts = []

    def persisted(self, product_id: str, scan_id: str):
        for store, owner, directory, failed in self.attempts:
            if owner == product_id:
                try:
                    store.publish(owner, directory, scan_id, failed)
                except (OSError, ValueError):
                    logger.warning("Cannot publish delivery diagnostics for %s", scan_id, exc_info=True)


@contextmanager
def diagnostic_round():
    batch = _Round()
    token = _round.set(batch)
    try:
        yield batch
    finally:
        _round.reset(token)


class DeliveryDiagnosticStore:
    def __init__(self, root: Path):
        self.root = Path(root).absolute()
        self.managed = self.root / "attempts-v1"

    def _safe(self, path: Path) -> bool:
        return (path.is_relative_to(self.root) and ".." not in path.parts
                and all(not _linked(p) for p in (path, *path.parents)))

    def start(self, product_id: str) -> Path:
        directory = self.managed / _key(product_id) / uuid4().hex
        if not self._safe(directory):
            raise OSError("unsafe delivery diagnostic directory")
        directory.mkdir(parents=True, exist_ok=False)
        return directory

    def finished(self, product_id: str, directory: Path, *, failed: bool):
        batch = _round.get()
        if batch is not None:
            batch.attempts.append((self, product_id, directory, failed))

    def publish(self, owner, directory, scan_id, failed):
        if not self._safe(directory) or directory.parent != self.managed / _key(owner):
            return
        files = []
        for name in sorted(_FILENAMES):
            path = directory / name
            if self._safe(path) and path.is_file():
                files.append(name)
        if not files:
            with suppress(OSError):
                directory.rmdir()
            return
        captured_at = max((directory / name).stat().st_mtime for name in files)
        data = dict(product_id=owner, scan_id=scan_id, attempt=directory.name,
                    failed=failed, files=files, captured_at=captured_at)
        pending = directory / (uuid4().hex + ".tmp")
        with pending.open("x", encoding="utf-8") as handle:
            json.dump(data, handle)
        pending.replace(directory / _MARKER)
        if not failed:
            self._apply(directory, files, DiagnosticReport(), False)

    def _record(self, directory: Path):
        marker = directory / _MARKER
        if not self._safe(marker) or not re.fullmatch(r"[a-f0-9]{32}", directory.name):
            return None
        try:
            if not marker.is_file() or marker.stat().st_size > 8192:
                return None
            data = json.loads(marker.read_text(encoding="utf-8"))
            if (directory.parent != self.managed / _key(data["product_id"])
                    or data["attempt"] != directory.name or not isinstance(data["scan_id"], str)
                    or not data["scan_id"] or type(data["failed"]) is not bool
                    or type(data["captured_at"]) not in (int, float)
                    or not isinstance(data["files"], list) or not data["files"]
                    or not set(data["files"]).issubset(_FILENAMES)
                    or len(set(data["files"])) != len(data["files"])):
                return None
            data["time"] = datetime.fromtimestamp(data["captured_at"], timezone.utc)
            return data
        except (AttributeError, OSError, KeyError, TypeError, OverflowError, ValueError):
            return None

    def _children(self, parent):
        if self._safe(parent) and parent.is_dir():
            yield from parent.iterdir()

    def product_ids(self):
        owners = set()
        for parent in self._children(self.managed):
            for directory in self._children(parent):
                if record := self._record(directory):
                    owners.add(record["product_id"])
                    break
        return owners

    def unowned_count(self):
        count = 0
        if not self._safe(self.root):
            return 1
        for parent, directories, filenames in os.walk(self.root):
            path = Path(parent)
            safe_dirs = [name for name in directories if not _linked(path / name)]
            count += len(directories) - len(safe_dirs)
            directories[:] = safe_dirs
            record = self._record(path)
            known = record["files"] if record else ()
            count += sum(name.lower().endswith(".png") and name not in known for name in filenames)
        return count

    def _usable(self, directory, record):
        for name in record["files"]:
            path = directory / name
            if self._safe(path) and path.is_file():
                with suppress(OSError, SyntaxError, ValueError, Image.DecompressionBombError):
                    with Image.open(path, formats=["PNG"]) as image:
                        image.verify()
                        return True
        return False

    def cleanup(self, product_id: str, *, now: datetime, dry_run: bool = False):
        report = DiagnosticReport()
        records = []
        for directory in self._children(self.managed / _key(product_id)):
            record = self._record(directory)
            if record and record["product_id"] == product_id:
                records.append((directory, record))
        newest = max(((r["time"], d.name) for d, r in records
                      if r["failed"] and self._usable(d, r)), default=None)
        for directory, record in records:
            expired = now - record["time"] >= timedelta(days=3)
            replaced = newest is not None and (record["time"], directory.name) < newest
            if not record["failed"] or expired or replaced:
                self._apply(directory, record["files"], report, dry_run)
            else:
                for name in record["files"]:
                    path = directory / name
                    if not self._safe(path):
                        report.review_count += 1
                    elif path.is_file():
                        report.protected_count += 1
        return report

    def _apply(self, directory, files, report, dry_run):
        complete = True
        for name in files:
            path = directory / name
            try:
                if not self._safe(path) or (path.exists() and not path.is_file()):
                    report.review_count += 1
                    complete = False
                elif path.is_file():
                    report.candidate_bytes += path.stat().st_size
                    report.candidate_count += 1
                    if not dry_run:
                        path.unlink()
                        report.deleted_count += 1
            except OSError:
                report.failed_count += 1
                complete = False
        if complete and not dry_run and self._safe(directory / _MARKER):
            try:
                (directory / _MARKER).unlink(missing_ok=True)
            except OSError:
                report.failed_count += 1
            with suppress(OSError):
                directory.rmdir()
