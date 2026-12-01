import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app.monitoring.application.delivery_diagnostics import DeliveryDiagnosticStore, diagnostic_round


class DeliveryDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = DeliveryDiagnosticStore(self.root)
        self.now = datetime.now(timezone.utc)

    def capture(self, product, age, failed):
        directory = self.store.start(product)
        file = directory / "delivery_before.png"
        Image.new("RGB", (4, 4), "red").save(file)
        timestamp = (self.now - age).timestamp()
        os.utime(file, (timestamp, timestamp))
        self.store.finished(product, directory, failed=failed)
        return file

    def test_persistence_boundary_and_retries(self):
        with diagnostic_round() as batch:
            failed = self.capture("p", timedelta(minutes=5), True)
            success = self.capture("p", timedelta(minutes=4), False)
            self.assertTrue(success.exists())
            self.assertEqual(self.store.product_ids(), set())
            batch.persisted("p", "scan-p-1")
        self.assertTrue(failed.exists())
        self.assertFalse(success.exists())
        with diagnostic_round():
            unproven = self.capture("p", timedelta(days=10), True)
        self.assertEqual(self.store.unowned_count(), 1)
        self.assertEqual(self.store.cleanup("p", now=self.now).deleted_count, 0)
        self.assertTrue(unproven.exists())

    def test_failure_retention_by_product_and_capture_time(self):
        with diagnostic_round() as batch:
            old = self.capture("p", timedelta(days=2), True)
            new = self.capture("p", timedelta(days=1), True)
            batch.persisted("p", "scan-p-2")
        with diagnostic_round() as batch:
            other = self.capture("../x", timedelta(days=1), True)
            batch.persisted("../x", "scan-x-2")
        preview = self.store.cleanup("p", now=self.now, dry_run=True)
        self.assertEqual((preview.candidate_count, preview.candidate_bytes), (1, old.stat().st_size))
        self.assertEqual(preview.protected_count, 1)
        self.assertTrue(old.exists())
        self.assertEqual(self.store.cleanup("p", now=self.now).deleted_count, 1)
        self.assertTrue(new.exists())
        self.assertTrue(other.exists())
        self.assertEqual(self.store.cleanup("p", now=self.now + timedelta(days=2)).deleted_count, 1)
        self.assertTrue(other.exists())
        self.assertEqual(self.store.product_ids(), {"../x"})

    def test_unknown_files_survive(self):
        legacy = self.root / "delivery_before.png"
        legacy.write_bytes(b"legacy")
        with diagnostic_round() as batch:
            file = self.capture("p", timedelta(days=5), True)
            unknown = file.with_name("unrelated.png")
            unknown.write_bytes(b"unknown")
            batch.persisted("p", "scan-1")
        self.assertEqual(self.store.unowned_count(), 2)
        self.assertEqual(self.store.cleanup("p", now=self.now).deleted_count, 1)
        self.assertTrue(legacy.exists() and unknown.exists())

    def test_locked_deletion_retries_and_corrupt_replacement_preserves_older(self):
        with diagnostic_round() as batch:
            older = self.capture("p", timedelta(days=2), True)
            broken = self.capture("p", timedelta(days=1), True)
            broken.write_bytes(b"not an image")
            batch.persisted("p", "scan-p")
        self.assertEqual(self.store.cleanup("p", now=self.now).deleted_count, 0)
        with patch.object(Path, "unlink", side_effect=PermissionError()):
            report = self.store.cleanup("p", now=self.now + timedelta(days=2))
        self.assertGreaterEqual(report.failed_count, 1)
        self.assertTrue(older.exists())
        self.store.cleanup("p", now=self.now + timedelta(days=2))
        self.assertFalse(older.exists())

    def test_untrusted_link_is_reported_without_touching_target(self):
        with diagnostic_round() as batch:
            file = self.capture("p", timedelta(days=5), True)
            batch.persisted("p", "scan-p")
        with tempfile.TemporaryDirectory() as external:
            group = file.parent
            real = Path(external) / "attempt"
            group.rename(real)
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(real), str(group))
            else:
                group.symlink_to(real, target_is_directory=True)
            try:
                self.assertEqual(self.store.unowned_count(), 1)
                self.assertEqual(self.store.cleanup("p", now=self.now).deleted_count, 0)
                self.assertTrue((real / file.name).is_file())
            finally:
                if os.name == "nt":
                    group.rmdir()
                else:
                    group.unlink()


class DiagnosticUseCaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_persistence_failure_and_concurrent_scans_keep_separate_diagnostics(self):
        import asyncio
        from app.monitoring.adapters.memory_repositories import (
            MemoryAlertRepository, MemoryProductRepository, MemoryScanRepository,
        )
        from app.monitoring.application.scan_product import ScanProduct
        from app.monitoring.domain.models import Product, ProductScanStatus, ScanObservation

        with tempfile.TemporaryDirectory() as folder:
            store = DeliveryDiagnosticStore(Path(folder))
            files = {}

            class Scanner:
                async def scan(self, product):
                    directory = store.start(product.id)
                    files[product.id] = directory / "delivery_before.png"
                    Image.new("RGB", (4, 4), "red").save(files[product.id])
                    await asyncio.sleep(0)
                    store.finished(product.id, directory, failed=False)
                    return ScanObservation(status=ProductScanStatus.HEALTHY)

            class Scans(MemoryScanRepository):
                async def add(self, scan):
                    if scan.product_id == "b":
                        raise RuntimeError("unavailable")
                    await super().add(scan)

            products = MemoryProductRepository([
                Product(key, "DE", "amazon", key, "", "", "") for key in ["a", "b"]
            ])
            use_case = ScanProduct(products, Scans(), MemoryAlertRepository(), Scanner())
            results = await asyncio.gather(use_case.execute("a"), use_case.execute("b"), return_exceptions=True)
            self.assertEqual(results[0].product.id, "a")
            self.assertIsInstance(results[1], RuntimeError)
            self.assertFalse(files["a"].exists())
            self.assertTrue(files["b"].exists())
            self.assertEqual(store.unowned_count(), 1)
