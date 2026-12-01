import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.monitoring.api.routes import MonitoringContainer, create_monitoring_app
from app.monitoring.domain.models import Alert, AlertStatus, AlertType
from app.monitoring.runtime_config import MonitoringRuntimeConfig


class AlertArchiveApiTests(unittest.TestCase):
    def test_archived_list_is_bounded_and_excludes_raw_metadata(self):
        container = MonitoringContainer.demo()
        with TestClient(create_monitoring_app(container)) as client:
            archive_time = datetime.now(timezone.utc) - timedelta(hours=13)
            for count in (2, 3):
                alert = Alert("reused-id", AlertType.PRODUCT_ADD_TO_CART_MISSING, AlertStatus.RESOLVED,
                              "p", count, "checked", {"internal": True})
                with patch("app.monitoring.adapters.memory_repositories.datetime") as clock:
                    clock.now.return_value = archive_time
                    client.portal.call(container.alerts.save, alert)
                self.assertEqual(client.post("/api/alerts/archive").json()["data"]["archived_count"], 1)

            response = client.get("/api/alerts/archived?limit=1")
            self.assertEqual(response.status_code, 200)
            row, = response.json()["data"]
            self.assertEqual(set(row), {
                "id", "alert_id", "type", "status", "product_id", "failure_count",
                "operator_note", "created_at", "updated_at", "archived_at", "archive_reason",
            })
            self.assertEqual(row["failure_count"], 3)
            self.assertEqual(row["archive_reason"], "retention_expired")
            self.assertEqual(client.get("/api/alerts/archived?limit=501").status_code, 422)

    def test_manual_archive_uses_configuration_and_moves_only_old_terminal_alert(self):
        container = MonitoringContainer.demo()
        config = MonitoringRuntimeConfig(alert_retention_hours=4)
        now = datetime.now(timezone.utc)
        with TestClient(create_monitoring_app(container, monitoring_config=config)) as client:
            for alert_id, status, age in (
                ("old-resolved", AlertStatus.RESOLVED, 5),
                ("recent-dismissed", AlertStatus.DISMISSED, 2),
                ("old-active", AlertStatus.OPEN, 13),
            ):
                alert = Alert(alert_id, AlertType.PRODUCT_ADD_TO_CART_MISSING, status, "p",
                              metadata={"source": "fixture"})
                with patch("app.monitoring.adapters.memory_repositories.datetime") as clock:
                    clock.now.return_value = now - timedelta(hours=age)
                    client.portal.call(container.alerts.save, alert)

            response = client.post("/api/alerts/archive")

            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["data"], {
                "archived_count": 1, "archived_ids": ["old-resolved"], "skipped_count": 0,
            })
            self.assertEqual({row["id"] for row in client.get("/api/alerts").json()["data"]},
                             {"recent-dismissed", "old-active"})
            snapshot, = client.portal.call(container.alerts.list_archived)
            self.assertEqual(snapshot.metadata, {"source": "fixture"})
            self.assertEqual(snapshot.archive_reason, "retention_expired")
