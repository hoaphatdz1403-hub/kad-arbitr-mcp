"""Offline content archive and Russian docket typography checks."""

from hashlib import sha256
import os
from pathlib import Path
from stat import S_IMODE
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from kad_archive import archive_pdf, match_case
from kad_pdf import saved_pdf
from kad_types import KadError
from test_pdf import _sample


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.folder = self.root / "pdf"
        self.data = _sample(labels=("Archive",))
        self.digest = sha256(self.data).hexdigest()
        self.target = self.folder / (self.digest + ".pdf")

    def test_private_save_and_reuse(self):
        path = archive_pdf(self.folder, self.data)
        self.assertEqual(path, self.target)
        self.assertEqual(S_IMODE(self.folder.stat().st_mode), 0o700)
        self.assertEqual(S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(saved_pdf(self.folder, self.digest), self.data)
        old = path.stat()
        with patch("kad_archive.kad_pdf.saved_pdf", wraps=saved_pdf) as verify:
            self.assertEqual(archive_pdf(self.folder, self.data), path)
            verify.assert_called_once_with(self.folder, self.digest)
        self.assertEqual(path.stat().st_ino, old.st_ino)
        self.assertEqual(path.stat().st_mtime_ns, old.st_mtime_ns)
        self.assertEqual(list(self.folder.iterdir()), [path])

    def test_reject_malformed_before_creating_folder(self):
        for bad in [b"", b"<html></html>", self.data[:-7], b"%PDF-1.5\ninvalid\n%%EOF"]:
            with self.assertRaises(KadError) as err:
                archive_pdf(self.folder, bad)
            self.assertEqual(err.exception.code, "invalid_pdf")
        self.assertFalse(self.folder.exists())

    def test_conflict_unchanged(self):
        self.folder.mkdir(mode=0o700)
        self.target.write_bytes(b"Other content")
        self.target.chmod(0o600)
        with self.assertRaises(KadError) as err:
            archive_pdf(self.folder, self.data)
        self.assertEqual(err.exception.code, "archive_conflict")
        self.assertEqual(self.target.read_bytes(), b"Other content")

    def test_reject_file_link_and_hardlink(self):
        self.folder.mkdir(mode=0o700)
        original = self.root / "other.pdf"
        original.write_bytes(self.data)
        original.chmod(0o600)
        self.target.symlink_to(original)
        with self.assertRaises(KadError):
            archive_pdf(self.folder, self.data)
        self.assertTrue(self.target.is_symlink())
        self.target.unlink()
        os.link(original, self.target)
        with self.assertRaises(KadError):
            archive_pdf(self.folder, self.data)
        self.assertEqual(original.read_bytes(), self.data)

    def test_reject_folder_link_and_parent_link(self):
        elsewhere = self.root / "other"
        elsewhere.mkdir(mode=0o700)
        self.folder.symlink_to(elsewhere, target_is_directory=True)
        for path in (self.folder, self.folder / "nested"):
            with self.assertRaises(KadError):
                archive_pdf(path, self.data)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_permissions_must_already_be_private(self):
        self.folder.mkdir(mode=0o700)
        self.folder.chmod(0o755)
        with self.assertRaises(KadError):
            archive_pdf(self.folder, self.data)
        self.assertFalse(self.target.exists())
        self.assertEqual(S_IMODE(self.folder.stat().st_mode), 0o755)
        self.folder.chmod(0o700)
        self.target.write_bytes(self.data)
        self.target.chmod(0o644)
        with self.assertRaises(KadError):
            archive_pdf(self.folder, self.data)
        self.assertEqual(S_IMODE(self.target.stat().st_mode), 0o644)

    def test_interrupted_publication_is_cleaned(self):
        with patch("kad_archive.os.fsync", side_effect=OSError("test")):
            with self.assertRaises(KadError):
                archive_pdf(self.folder, self.data)
        self.assertEqual(list(self.folder.iterdir()), [])


class MatchCaseTest(unittest.TestCase):
    def test_short_year_before_date_on_next_line(self):
        for date in ("18 апреля 2025 года", "08 марта 2025 г.", "01.10.2025"):
            self.assertTrue(match_case("Дело № А40-76543/24 \r\n " + date, "А40-76543/2024"))
        for suffix in (" 24", "\n24", "\n2 4", "\n24 г.", "\n24 руб.", "\n24.99.2024"):
            self.assertFalse(match_case("А40-76543/20" + suffix, "А40-76543/2020"))

    def test_typography(self):
        for s in [
            "Дело №А40-76543/2024",
            "№ A40—76543 / 24-125-123",
            "дело № а 40 − 76\u202f543 ∕ 2 0 2 4 г.",
            "А4\u200b0 ‑\n76\u00a0543\t/ 2024.",
            "(A40‐76543⁄24)",
            "А40-5555/2024, А40-76543/2024 и другие",
        ]:
            self.assertTrue(match_case(s, "А40-76543/2024"), s)
        self.assertTrue(match_case("№ A40-76543/2024", "А 40 – 76543 / 24"))
        self.assertTrue(match_case("№ А40-76543/99", "А40-76543/1999"))

    def test_partial_matches(self):
        for s in [
            "КА40-76543/2024",
            "А400-76543/2024",
            "А40-765430/2024",
            "А40-76543/20240",
            "А40-76543/2024Б",
            "А40-76543/2023",
            "А40-76543/1924",
            "нет номера",
            "",
        ]:
            self.assertFalse(match_case(s, "A40-76543/2024"), s)
        self.assertFalse(match_case("А40-76543/20 24", "А40-76543/2020"))
        self.assertFalse(match_case("А40-76543/2024", ".*"))
