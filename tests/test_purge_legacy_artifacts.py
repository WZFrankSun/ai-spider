import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.monitoring.entrypoints.purge_legacy_artifacts import purge_legacy_artifacts


class LegacyArtifactPurgeTests(unittest.TestCase):
    def test_default_dry_run_and_execute_preserve_recent_indexed_and_other_files(self):
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("old.png", "recent.png", "indexed.png", "notes.txt"):
                path = root / name
                path.write_bytes(b"test")
                stamp = (now - timedelta(days=1 if name == "recent.png" else 4)).timestamp()
                os.utime(path, (stamp, stamp))
            options = {"now": now, "indexed_paths": {"indexed.png"}}
            report = purge_legacy_artifacts(root, **options)
            self.assertEqual((report.file_count, report.total_bytes, report.executed), (1, 4, False))
            self.assertTrue((root / "old.png").exists())
            report = purge_legacy_artifacts(root, execute=True, **options)
            self.assertEqual((report.file_count, report.total_bytes, report.executed), (1, 4, True))
            self.assertEqual({path.name for path in root.iterdir()}, {"recent.png", "indexed.png", "notes.txt"})
