"""Offline tests using a private temporary download folder and generated PDFs."""

import os
from pathlib import Path
import plistlib
import time
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import kad_chrome as chrome
from kad_types import KadError
from test_pdf import _sample

CASE = "А40-123/2024"
NAME = "A40-123-2024_20240615_Act.pdf"
URL = (
    "https://kad.arbitr.ru/Kad/PdfDocument/11111111-1111-1111-1111-111111111111/"
    "22222222-2222-2222-2222-222222222222/" + NAME
)


class ChromeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.downloads = self.root / "Downloads"
        self.downloads.mkdir()
        self.enterContext(patch.object(chrome, "DOWNLOADS", self.downloads))
        self.origin = self.enterContext(patch.object(chrome, "original", return_value=URL))
        self.path = self.downloads / NAME
        self.archive = self.root / "archive"
        self.data = _sample(labels=("A40-123/2024", "Page two"))

    def reject(self, code, fn, *args):
        with self.assertRaises(KadError) as err:
            fn(*args)
        self.assertEqual(err.exception.code, code)

    def test_newest_verified_copy(self):
        self.path.write_bytes(b"older copy")
        os.utime(self.path, (time.time() - 60,) * 2)
        copy = self.path.with_name(self.path.stem + " (2).pdf")
        copy.write_bytes(self.data)
        source = URL.replace("Kad/PdfDocument", "Document/Pdf") + "?isAddStamp=True"
        self.origin.return_value = source
        self.assertEqual(chrome.receive(URL, CASE), (self.data, source))
        self.origin.assert_called_once_with(copy)

    def test_html_and_partial_file_cannot_mask_verified_download(self):
        copy = self.path.with_name(self.path.stem + " (4).pdf")
        copy.write_bytes(b"<html>Other page</html>")
        self.reject("invalid_pdf", chrome.receive, URL, CASE)
        partial = self.path.with_name(self.path.stem + " (5).pdf")
        partial.write_bytes(b"%PDF-1.5\nincomplete")
        self.reject("invalid_pdf", chrome.receive, URL, CASE)
        self.path.write_bytes(self.data)
        os.utime(self.path, (time.time() - 60,) * 2)
        self.assertEqual(chrome.receive(URL, CASE), (self.data, URL))

    def test_time_and_name(self):
        self.path.write_bytes(self.data)
        (self.downloads / (NAME + ".crdownload")).write_bytes(self.data)
        for age in (chrome.MAX_AGE + 60, -120):
            os.utime(self.path, (time.time() - age,) * 2)
            self.reject("download_pending", chrome.receive, URL, CASE)
        self.reject("mismatch", chrome.receive, URL, "А40-12/2024")
        self.origin.assert_not_called()

    def test_links(self):
        other = self.root / "other.pdf"
        other.write_bytes(self.data)
        self.path.symlink_to(other)
        self.reject("download_pending", chrome.receive, URL, CASE)
        self.path.unlink()
        os.link(other, self.path)
        self.reject("invalid_download", chrome.receive, URL, CASE)
        alias = self.root / "link"
        alias.symlink_to(self.downloads, target_is_directory=True)
        with patch.object(chrome, "DOWNLOADS", alias):
            self.reject("downloads_unavailable", chrome.receive, URL, CASE)
        self.origin.assert_not_called()

    def test_provenance(self):
        self.path.write_bytes(self.data)
        self.origin.side_effect = KadError("unverified_origin", "no metadata")
        self.reject("unverified_origin", chrome.receive, URL, CASE)
        self.origin.side_effect = None
        for part in ("11111111", "22222222"):
            self.origin.return_value = URL.replace(part, "33333333")
            self.reject("origin_mismatch", chrome.receive, URL, CASE)

    def test_later_page_requires_first_pages(self):
        result = chrome.read_verified(self.data, CASE, self.archive, {"first_page": 2})
        self.assertEqual(result["matching_pages"], [1])
        self.assertEqual(result["pages"][0]["text"], "Page two")
        self.assertEqual(Path(result["saved_path"]).read_bytes(), self.data)

    def test_unverified_not_archived(self):
        for labels in [("",), ("A40-1234/2024",), ("", "", "", "A40-123/2024")]:
            self.reject(
                "case_not_confirmed",
                chrome.read_verified,
                _sample(labels=labels),
                CASE,
                self.archive,
                {},
            )
        self.reject("invalid_pdf", chrome.read_verified, b"not PDF", CASE, self.archive, {})
        self.assertFalse(self.archive.exists())


class MetadataTest(unittest.TestCase):
    @patch.object(chrome.sys, "platform", "darwin")
    @patch.object(chrome.subprocess, "run")
    def test_mac_metadata_is_first_url_only(self, run):
        run.return_value.stdout = plistlib.dumps([URL], fmt=plistlib.FMT_BINARY).hex().encode()
        self.assertEqual(chrome.original(Path(NAME)), URL)
        for raw in (b"", b"invalid", plistlib.dumps(["https://example.invalid/", URL]).hex().encode()):
            run.return_value.stdout = raw
            with self.assertRaises(KadError) as err:
                chrome.original(Path(NAME))
            self.assertEqual(err.exception.code, "unverified_origin")
