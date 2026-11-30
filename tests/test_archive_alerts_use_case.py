import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

from app.monitoring.application.archive_alerts import ArchiveAlerts
from app.monitoring.domain.models import Alert, AlertStatus, AlertType


class ArchiveAlertsTests(unittest.IsolatedAsyncioTestCase):
    async def test_rechecks_candidates_and_reports_only_moved_ids(self):
        now = datetime(2026, 11, 30, tzinfo=timezone.utc)
        candidates = [
            Alert(str(i), AlertType.PRODUCT_ADD_TO_CART_MISSING, status, "p",
                  updated_at=now - timedelta(hours=13))
            for i, status in enumerate((AlertStatus.OPEN, AlertStatus.RESOLVED, AlertStatus.DISMISSED))
        ]
        repository = AsyncMock()
        repository.list_archivable.return_value = candidates
        repository.archive.side_effect = [1, 0]

        result = await ArchiveAlerts(repository).execute(now=now)

        repository.list_archivable.assert_awaited_once_with(before=now - timedelta(hours=12))
        self.assertEqual([call.args[0][0].id for call in repository.archive.await_args_list], ["1", "2"])
        self.assertTrue(all(call.kwargs == {"reason": "retention_expired"}
                            for call in repository.archive.await_args_list))
        self.assertEqual((result.archived_count, result.archived_ids, result.skipped_count), (1, ["1"], 2))

    async def test_empty_candidates_do_not_write(self):
        repository = AsyncMock()
        repository.list_archivable.return_value = []
        result = await ArchiveAlerts(repository).execute()
        repository.archive.assert_not_awaited()
        self.assertEqual((result.archived_count, result.archived_ids, result.skipped_count), (0, [], 0))
