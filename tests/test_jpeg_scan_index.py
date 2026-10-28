import copy
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from recovery_core import jpeg
from recovery_core.common import RecoveryError, read_json
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from recovery_core.journal import run_stage
from test_carving import BitmapBackend, make_image
from test_jpeg import minimal_jpeg


class JpegScanIndexTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.backend = BitmapBackend()
        self.payload = minimal_jpeg()
        self.image = make_image(self.root / "source.img", [(1022, self.payload), (2047, self.payload)])

    def scan(self, *, max_candidates=2):
        return jpeg.scan_jpeg(self.image, 3, 512, backend=self.backend, max_candidates=max_candidates)

    def test_split_signatures_keep_identical_content_at_different_offsets(self):
        # Each SOI crosses a read boundary, with two bytes and one byte in the preceding block.
        with patch.object(jpeg, "BLOCK", 512), patch.object(jpeg, "inspect_jpeg", wraps=jpeg.inspect_jpeg) as inspect:
            rows, summary = self.scan()
        self.assertEqual([row["carving"]["image_offset"] for row in rows], [3 * 512 + 1022, 3 * 512 + 2047])
        self.assertEqual([row["carving"]["sha256"] for row in rows], [hashlib.sha256(self.payload).hexdigest()] * 2)
        self.assertEqual(summary["signature_checks"], 2)
        self.assertEqual(inspect.call_count, 2)

    def test_saved_candidate_reencountered_in_boundary_tail_is_not_rechecked(self):
        expected = self.scan()
        first = expected[0][0]
        saved = dict(candidates=[first], cursor=first["carving"]["image_offset"] + 2,
                     checks=1, ambiguous=0, limited=0, budget=16 * 1024 * 1024)
        with patch.object(jpeg, "partial", return_value=copy.deepcopy(saved)), \
                patch.object(jpeg, "inspect_jpeg", wraps=jpeg.inspect_jpeg) as inspect:
            self.assertEqual(self.scan(), expected)
        self.assertEqual(inspect.call_count, 1)
        # Skipping the existing offset must not bypass the limit for a new, equally valid image.
        with patch.object(jpeg, "partial", return_value=copy.deepcopy(saved)), \
                self.assertRaisesRegex(RecoveryError, "max-candidates"):
            self.scan(max_candidates=1)

    def test_failed_signatures_still_consume_checks_and_validation_bytes(self):
        malformed = b"\xff\xd8\xff\xd8"
        self.image = make_image(self.image, [(512, malformed), (1022, malformed), (1536, self.payload)])
        checkpoints = []
        with patch.object(jpeg, "BLOCK", 512), \
                patch.object(jpeg, "save_partial", side_effect=lambda value, **kwargs: checkpoints.append(copy.deepcopy(value))):
            rows, summary = self.scan(max_candidates=1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(summary["signature_checks"], 3)
        self.assertEqual(checkpoints[-1]["checks"], 3)
        self.assertEqual(checkpoints[-1]["budget"], 16 * 1024 * 1024 - sum(64 * 512 - at for at in (512, 1022, 1536)))
        with patch.object(jpeg, "MAX_CHECKS", 2), self.assertRaisesRegex(RecoveryError, "signature count"):
            self.scan(max_candidates=1)

    def test_invalid_saved_offset_is_rejected_before_indexing(self):
        rows, _ = self.scan()
        rows[0]["carving"]["image_offset"] = []
        saved = dict(candidates=rows, cursor=3 * 512, checks=2, ambiguous=0, limited=0, budget=1024)
        with patch.object(jpeg, "partial", return_value=saved), self.assertRaises(RecoveryError):
            self.scan()

    def test_cancelled_scan_reloads_saved_candidates_and_finishes_identically(self):
        self.image = make_image(self.image, [(512, self.payload), (1536, self.payload)])
        source_hash = hashlib.sha256(self.image.read_bytes()).hexdigest()
        expected = self.scan()
        path = self.root / "progress.json"
        state = {"schema_version": 1, "stages": {}}
        control = TaskControl()

        def changed(event):
            if event["phase"] == "jpeg" and event["completed"] >= 1536:
                control.cancelled.set()

        control.progress = changed
        with task_scope(control), patch.object(jpeg, "BLOCK", 512), self.assertRaises(OperationCancelled):
            run_stage(state, "jpeg", path, self.scan)
        saved = read_json(path)
        self.assertEqual(len(saved["stages"]["jpeg"]["partial"]["candidates"]), 1)
        with patch.object(jpeg, "BLOCK", 512):
            self.assertEqual(run_stage(saved, "jpeg", path, self.scan), expected)
        self.assertEqual(hashlib.sha256(self.image.read_bytes()).hexdigest(), source_hash)
