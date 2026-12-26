"""Offline checks. All PDF inputs are generated in memory for the current test."""

from hashlib import sha256
from pathlib import Path
from stat import S_IMODE
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from kad_batch_pdf import process_pdf
from kad_types import KadError
from test_pdf import _sample


CASE = "А00-987654/2020"
HEAD = "Case A00-987654/20"


class BatchPdfTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)

    def run_pdf(self, *labels, index=1):
        data = _sample(labels=labels)
        result = process_pdf(data, CASE, self.out, index)
        pdf, txt = self.out / result["pdf"], self.out / result["txt"]
        self.assertEqual(pdf.read_bytes(), data)
        self.assertEqual(result["size_bytes"], len(data))
        self.assertEqual(result["sha256"], sha256(data).hexdigest())
        self.assertEqual(result["txt_sha256"], sha256(txt.read_bytes()).hexdigest())
        self.assertEqual(result["pages"], len(labels))
        self.assertEqual(S_IMODE(pdf.stat().st_mode), 0o600)
        self.assertEqual(S_IMODE(txt.stat().st_mode), 0o600)
        return result, txt.read_text()

    def test_multiple_windows(self):
        labels = [HEAD] + [f"Page {n}" for n in range(2, 23)]
        r, text = self.run_pdf(*labels)
        self.assertEqual(r["pdf"], "PDF/0001.pdf")
        self.assertEqual(r["txt"], "Тексты/0001.txt")
        self.assertEqual(r["chars"], sum(map(len, labels)))
        self.assertTrue(r["read_complete"])
        self.assertFalse(r["warnings"])
        self.assertEqual(text.count("--- Страница"), len(labels))
        for n, label in enumerate(labels, 1):
            self.assertIn(f"--- Страница {n} из 22 ---\n{label}\n", text)

    def test_shared_budget_retries_last_page(self):
        labels = [HEAD, "X" * 21000, "Y" * 21000, "Last"]
        r, text = self.run_pdf(*labels, index=10001)
        self.assertEqual(r["pdf"], "PDF/10001.pdf")
        self.assertTrue(r["read_complete"])
        self.assertIn(labels[2], text)
        self.assertEqual(r["chars"], sum(map(len, labels)))
        self.assertEqual(text.count("Страница 3 из"), 1)

    def test_oversized_page_and_blank(self):
        r, text = self.run_pdf(HEAD, "X" * 40001, "", "Last")
        self.assertFalse(r["read_complete"])
        self.assertEqual(len(r["warnings"]), 2)
        self.assertEqual(r["chars"], len(HEAD) + 40000 + 4)
        self.assertIn("обрезан", text)
        self.assertIn("скан", text)
        self.assertIn("Last", text)

    def test_short_form(self):
        r, _ = self.run_pdf(HEAD + " " * 300 + "Judge")
        self.assertTrue(r["short_form"])
        self.assertTrue(r["read_complete"])
        self.assertIn("бланк", r["warnings"][0])

    def test_invalid_responses(self):
        data = _sample(labels=(HEAD,))
        for bad in (b"<html>", b"<html>%%EOF", data[:-8], b"%PDF-1.4\n%%EOF"):
            with self.assertRaises(KadError) as error:
                process_pdf(bad, CASE, self.out, 1)
            self.assertEqual(error.exception.code, "invalid_pdf")
        for bad in ("../", True, 0, 1.0, -1):
            with self.assertRaises(KadError):
                process_pdf(data, CASE, self.out, bad)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_case_not_confirmed(self):
        for labels in [("A00-987654/2021",), ("",), ("1", "2", "3", HEAD)]:
            with self.assertRaises(KadError) as error:
                process_pdf(_sample(labels=labels), CASE, self.out, 1)
            self.assertEqual(error.exception.code, "case_not_confirmed")
        self.assertEqual(list(self.out.iterdir()), [])

    def test_repeated_data_and_existing_text_rejected(self):
        self.run_pdf(HEAD)
        with self.assertRaises(KadError) as error:
            self.run_pdf(HEAD)
        self.assertEqual(error.exception.code, "archive_conflict")
        target = self.out / "Тексты/0002.txt"
        target.write_bytes(b"original")
        with self.assertRaises(KadError) as error:
            self.run_pdf(HEAD, index=2)
        self.assertEqual(error.exception.code, "archive_conflict")
        self.assertEqual(target.read_bytes(), b"original")
        self.assertFalse((self.out / "PDF/0002.pdf").exists())
        self.assertFalse(list(self.out.glob("*/.incoming-*")))

    def test_reject_symlinks_and_public_directory(self):
        target = self.out / "other"
        target.mkdir(mode=0o700)
        link = self.out / "PDF"
        link.symlink_to(target, target_is_directory=True)
        with self.assertRaises(KadError):
            self.run_pdf(HEAD)
        self.assertEqual(list(target.iterdir()), [])
        link.unlink()
        target.chmod(0o755)
        with self.assertRaises(KadError):
            process_pdf(_sample(labels=(HEAD,)), CASE, target, 1)
        self.assertEqual(list(target.iterdir()), [])

    def test_missing_page_is_not_treated_as_complete(self):
        data = _sample(labels=(HEAD,))
        wrong = dict(first_page=1, total_pages=2, sha256=sha256(data).hexdigest(), pages=[{"page": 2}])
        with patch("kad_batch_pdf.extract_pdf", return_value=wrong), self.assertRaises(KadError):
            process_pdf(data, CASE, self.out, 1)

    def test_io_failure_rolls_back(self):
        with patch("kad_batch_pdf.os.fsync", side_effect=OSError("full")), self.assertRaises(KadError):
            self.run_pdf(HEAD)
        self.assertFalse(list(self.out.glob("*/*")))
