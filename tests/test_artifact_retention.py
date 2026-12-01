import tempfile
import unittest
from pathlib import Path
from contextlib import chdir
from unittest.mock import patch

from app.monitoring.adapters.artifact_store_local import LocalArtifactStore
from app.monitoring.application.artifact_cleanup import ArtifactCleanup
from app.monitoring.application.evidence_links import evidence_path
from app.monitoring.application.ports import ArtifactRecord


def artifact(artifact_id, status, created_at, *, product_id="product-1"):
    return ArtifactRecord(artifact_id, product_id, "DE", "amazon", "SKU", "full",
                          artifact_id, created_at, scan_status=status)


class ArtifactRetentionTests(unittest.TestCase):
    def test_invalid_retention_days_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                ArtifactCleanup(None, None, LocalArtifactStore(directory), scans=None, retention_days=0)

    def test_evidence_path_accepts_legacy_absolute_and_relative_names(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "file.png"
            self.assertEqual(evidence_path(root, str(path)), evidence_path(root, "file.png"))
            self.assertIsNone(evidence_path(root, str(root.parent / "other.png")))
            self.assertIsNone(evidence_path(root, "../other.png"))
            with chdir(root.parent):
                self.assertEqual(evidence_path(root, str(Path(root.name) / "file.png")), path.resolve())

    def test_evidence_path_rejects_link_outside_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            original = Path.resolve

            def resolved(path, *args, **kwargs):
                if path == root / "link.png":
                    return root.parent / "outside.png"
                return original(path, *args, **kwargs)

            with patch.object(Path, "resolve", resolved):
                self.assertIsNone(evidence_path(root, "link.png"))
