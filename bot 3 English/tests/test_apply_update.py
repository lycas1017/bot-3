import os
import tempfile
import unittest
import zipfile
from unittest import mock

import apply_update


class ApplyUpdatePaths(unittest.TestCase):
    def test_windows_and_posix_traversal_paths_are_rejected(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(apply_update, "HERE", root):
            for name in ("..\\..\\outside.txt", "../outside.txt", "/outside.txt", "C:\\outside.txt",
                         "\\\\server\\share\\outside.txt", "sub/../outside.txt", "sub//file.txt"):
                with self.subTest(name=name), self.assertRaises(RuntimeError):
                    apply_update._safe_destination(name)

    def test_mixed_separator_path_is_resolved_inside_the_bot(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(apply_update, "HERE", root):
            parts, dst = apply_update._safe_destination("logs\\city\\state.json")
            self.assertEqual(parts, ["logs", "city", "state.json"])
            self.assertEqual(os.path.commonpath((root, dst)), root)

    def test_entire_archive_is_checked_before_any_file_is_replaced(self):
        with tempfile.TemporaryDirectory() as root:
            archive = os.path.join(root, "update.zip")
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("safe.txt", "would otherwise be installed")
                z.writestr("..\\..\\outside.txt", "blocked")
            with mock.patch.object(apply_update, "HERE", root), \
                    mock.patch.object(apply_update, "ZIP", archive), \
                    mock.patch.object(apply_update, "BACKUP", os.path.join(root, "backup")), \
                    mock.patch.object(apply_update, "LOG", os.path.join(root, "logs", "update.log")):
                self.assertEqual(apply_update.main(), 1)
            self.assertFalse(os.path.exists(os.path.join(root, "safe.txt")))


if __name__ == "__main__":
    unittest.main()
