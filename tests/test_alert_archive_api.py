import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.monitoring.api.routes import MonitoringContainer, create_monitoring_app
from app.monitoring.domain.models import Alert, AlertStatus, AlertType
from app.monitoring.runtime_config import MonitoringRuntimeConfig


class AlertArchiveApiTests(unittest.TestCase):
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
            self.assertEqual(response.json(), {
                "archived_count": 1, "archived_ids": ["old-resolved"], "skipped_count": 0,
            })
            self.assertEqual({row["id"] for row in client.get("/api/alerts").json()},
                             {"recent-dismissed", "old-active"})
            snapshot, = client.portal.call(container.alerts.list_archived)
            self.assertEqual(snapshot.metadata, {"source": "fixture"})
            self.assertEqual(snapshot.archive_reason, "retention_expired")
