import importlib
import tempfile
import unittest

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

from app.monitoring.adapters.artifact_store_local import LocalArtifactStore
from app.monitoring.adapters.mysql.artifact_repository import SqlAlchemyArtifactRepository
from app.monitoring.adapters.mysql.engine import create_session_factory, create_sqlalchemy_engine
from app.monitoring.adapters.mysql.models import Base
import test_playwright_scanner as scanner_tests
from playwright.async_api import TimeoutError as PlaywrightTimeoutError


class ArtifactIndexingTests(unittest.IsolatedAsyncioTestCase):
    async def test_scan_indexes_both_files_with_final_status_and_relative_paths(self):
        engine = create_sqlalchemy_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        repository = SqlAlchemyArtifactRepository(create_session_factory(engine))
        with tempfile.TemporaryDirectory() as root:
            for page, expected_status, types in (
                (scanner_tests.FakePage(), "healthy", {"full", "roi"}),
                (scanner_tests.FakePage(selector_error=PlaywrightTimeoutError("missing")), "technical_failure", {"full"}),
            ):
                item = scanner_tests.product()
                item.id = expected_status
                scanner, _ = scanner_tests.PlaywrightScannerTests().build(page)
                scanner.artifact_store = LocalArtifactStore(root)
                scanner.artifact_repository = repository
                scanner.roi_profile_loader = scanner_tests.FakeRoiProfileLoader()
                scanner.roi_cropper = scanner_tests.FakeRoiCropper()

                result = await scanner.scan(item)
                records = await repository.list_for_product(item.id)

                self.assertEqual(result.status.value, expected_status)
                self.assertEqual({row.artifact_type for row in records}, types)
                for row in records:
                    self.assertEqual(row.scan_status, expected_status)
                    self.assertEqual(row.path, row.artifact_id)
                    self.assertTrue((scanner.artifact_store.root / row.path).is_file())

    def test_migration_adds_and_removes_column_in_isolation(self):
        migration = importlib.import_module("migrations.versions.006_artifacts_scan_status")
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            connection.execute(text("CREATE TABLE artifacts (id VARCHAR(160) PRIMARY KEY)"))
            connection.execute(text("INSERT INTO artifacts (id) VALUES ('existing')"))
            migration.upgrade()
            self.assertEqual(connection.execute(text("SELECT scan_status FROM artifacts")).scalar_one(), "")
            migration.downgrade()
            self.assertEqual([c["name"] for c in inspect(connection).get_columns("artifacts")], ["id"])
            self.assertEqual(connection.execute(text("SELECT id FROM artifacts")).scalar_one(), "existing")
