import io
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from app.monitoring.entrypoints.logging_setup import configure_service_logging
from app.monitoring.runtime_config import load_monitoring_config


class ServiceLoggingTests(unittest.TestCase):
    def setUp(self):
        self.console = io.StringIO()
        self.logger = logging.getLogger("app.monitoring.logging_fixture")
        for name in ("app", "uvicorn"):
            logger = logging.getLogger(name)
            original = (logger.handlers[:], logger.level, logger.propagate)
            self.addCleanup(self.restore, logger, original)

    @staticmethod
    def restore(logger, original):
        handlers, level, propagate = original
        for handler in logger.handlers:
            if handler not in handlers:
                handler.close()
        logger.handlers, logger.level, logger.propagate = handlers, level, propagate

    def test_logging_is_idempotent_and_keeps_secret_out_of_both_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            configure_service_logging(root, "INFO", stream=self.console, now=lambda: 900000)
            configure_service_logging(root, "INFO", stream=self.console, now=lambda: 900000)
            try:
                raise ValueError("postgres://user:DB-SECRET@host/?cookie=COOKIE-SECRET")
            except ValueError:
                self.logger.exception("Authorization: API-SECRET", extra={"event": "service_startup_failed", "stage": "startup"})
            file = (root / "service.log").read_text(encoding="utf-8")
            for output in (file, self.console.getvalue()):
                self.assertEqual(output.count("service_startup_failed"), 1)
                self.assertIn("ValueError", output)
                for secret in ("DB-SECRET", "COOKIE-SECRET", "API-SECRET"):
                    self.assertNotIn(secret, output)
            self.restore(logging.getLogger("app"), ([], logging.NOTSET, True))
            self.restore(logging.getLogger("uvicorn"), ([], logging.NOTSET, True))

    def test_retention_and_unwritable_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            obsolete = root / "service.log.2"
            unrelated = root / "other.log"
            for path in (obsolete, unrelated):
                path.write_text("fixture", encoding="utf-8")
                os.utime(path, (295200, 295200))
            configure_service_logging(root, "INFO", stream=self.console, now=lambda: 900000)
            self.assertFalse(obsolete.exists())
            self.assertTrue(unrelated.exists())
            configure_service_logging(unrelated, "INFO", stream=self.console)
            self.assertIn("log_file_unavailable", self.console.getvalue())

    def test_invalid_level_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "MONITORING_LOG_LEVEL"):
            load_monitoring_config({"MONITORING_LOG_LEVEL": "debug"})

    def test_application_startup_failure_survives_process_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, "app.py"],
                env=dict(os.environ, MONITORING_MODE="real", MONITORING_DATABASE_URL="",
                         MONITORING_WORKBUDDY_ENABLED="false",
                         MONITORING_LOG_DIR=directory, MONITORING_LOG_LEVEL="INFO"),
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(result.returncode, 1)
            output = (Path(directory) / "service.log").read_text(encoding="utf-8")
            self.assertIn('"event": "service_startup_failed"', output)
            self.assertIn('"stage": "application"', output)

    def test_file_rolls_at_size_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            configure_service_logging(root, "INFO", stream=self.console)
            logger = logging.getLogger("app")
            file = logger.handlers[1]
            try:
                # 用小文件触发同一轮转逻辑。
                file.maxBytes = 260
                self.logger.info("fixture")
                self.logger.info("fixture")
                self.assertTrue((root / "service.log.1").is_file())
            finally:
                file.close()
