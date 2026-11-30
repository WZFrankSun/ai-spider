import importlib
import unittest
from datetime import datetime, timezone

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Integer, create_engine, inspect, select
from sqlalchemy.orm import Session

from app.monitoring.adapters.mysql.models import AlertArchiveModel


class AlertArchiveMigrationTests(unittest.TestCase):
    def test_upgrade_and_downgrade_preserve_independent_archive_rows(self):
        migration = importlib.import_module("migrations.versions.005_alert_archives")
        self.assertEqual(migration.revision, "005_alert_archives")
        self.assertEqual(migration.down_revision, "004_deleted_product_ids")
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        archived_at = datetime(2026, 11, 30, tzinfo=timezone.utc)

        with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            inspector = inspect(connection)
            columns = {column["name"]: column for column in inspector.get_columns("alert_archives")}
            self.assertEqual(set(columns), set(AlertArchiveModel.__table__.columns.keys()))
            self.assertIsInstance(columns["id"]["type"], Integer)
            self.assertEqual(inspector.get_pk_constraint("alert_archives")["constrained_columns"], ["id"])
            indexes = inspector.get_indexes("alert_archives")
            self.assertEqual(
                {tuple(index["column_names"]): bool(index["unique"]) for index in indexes},
                {(name,): False for name in ("alert_id", "type", "status", "product_id")},
            )

            with Session(bind=connection) as session:
                for count in (2, 5):
                    session.add(AlertArchiveModel(
                        alert_id="alert-item",
                        type="PRODUCT_ADD_TO_CART_MISSING",
                        status="resolved",
                        product_id="item",
                        failure_count=count,
                        operator_note="confirmed",
                        metadata_json={"count": count},
                        created_at=archived_at,
                        updated_at=archived_at,
                        archived_at=archived_at,
                        archive_reason="retention_expired",
                    ))
                session.flush()
                rows = session.scalars(select(AlertArchiveModel).order_by(AlertArchiveModel.id)).all()
                self.assertEqual([row.alert_id for row in rows], ["alert-item", "alert-item"])
                self.assertNotEqual(rows[0].id, rows[1].id)
                self.assertEqual([row.failure_count for row in rows], [2, 5])
                self.assertEqual([row.metadata_json for row in rows], [{"count": 2}, {"count": 5}])

            migration.downgrade()
            self.assertFalse(inspect(connection).has_table("alert_archives"))
