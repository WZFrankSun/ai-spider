import unittest
from datetime import datetime, timedelta, timezone

from app.monitoring.domain.models import Alert, AlertStatus, AlertType
from app.monitoring.domain.policies import ARCHIVABLE_ALERT_STATUSES, is_archivable


class ArchivePolicyTests(unittest.TestCase):
    def test_only_terminal_alerts_past_retention_are_archivable(self):
        now = datetime(2026, 11, 30, tzinfo=timezone.utc)
        self.assertEqual(ARCHIVABLE_ALERT_STATUSES, {AlertStatus.RESOLVED, AlertStatus.DISMISSED})
        for status in AlertStatus:
            alert = Alert("alert-p", AlertType.PRODUCT_ADD_TO_CART_MISSING, status, "p")
            with self.subTest(status=status):
                alert.updated_at = now - timedelta(hours=12)
                self.assertFalse(is_archivable(alert, now=now, retention_hours=12))
                alert.updated_at -= timedelta(seconds=1)
                self.assertEqual(is_archivable(alert, now=now, retention_hours=12),
                                 status in ARCHIVABLE_ALERT_STATUSES)

    def test_missing_timestamp_and_naive_utc(self):
        now = datetime(2026, 11, 30, tzinfo=timezone.utc)
        alert = Alert("alert-p", AlertType.PRODUCT_ADD_TO_CART_MISSING, AlertStatus.RESOLVED, "p")
        self.assertFalse(is_archivable(alert, now=now, retention_hours=12))
        alert.created_at = (now - timedelta(hours=13)).replace(tzinfo=None)
        self.assertTrue(is_archivable(alert, now=now, retention_hours=12))
        alert.updated_at = now
        self.assertFalse(is_archivable(alert, now=now, retention_hours=12))
        with self.assertRaises(ValueError):
            is_archivable(alert, now=now, retention_hours=0)
