"""Offline exercises for the MCP PDF reader. All inputs are built in memory."""

import hashlib
import io
import subprocess
import unittest
from unittest.mock import patch

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from kad_pdf import extract_pdf


def _sample(encrypted=False, labels=("Order One", "", "Order Three", "Order Four")):
    writer = PdfWriter()
    for label in labels:
        page = writer.add_blank_page(width=200, height=200)
        if label:
            font = DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"),
                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                }
            )
            if label == "ABC":
                cmap = DecodedStreamObject()
                cmap.set_data(
                    b"begincmap\n1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
                    b"3 beginbfchar\n<41> <0410>\n<42> <043A>\n<43> <0442>\nendbfchar\nendcmap"
                )
                font[NameObject("/ToUnicode")] = cmap
            page[NameObject("/Resources")] = DictionaryObject(
                {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
            )
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 10 Tf 10 70 Td ({label}) Tj ET".encode())
            page[NameObject("/Contents")] = stream
    if encrypted:
        writer.encrypt("demo-password")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


class PDFTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = _sample()

    def test_first_window(self):
        d = extract_pdf(self.data)
        self.assertEqual(d["sha256"], hashlib.sha256(self.data).hexdigest())
        self.assertEqual(d["size_bytes"], len(self.data))
        self.assertEqual((d["first_page"], d["total_pages"], d["next_page"]), (1, 4, 4))
        self.assertEqual([p["text"] for p in d["pages"]], ["Order One", "", "Order Three"])
        self.assertEqual(d["pages_without_text"], [2])
        self.assertTrue(d["text_available"])
        self.assertFalse(d["truncated"])

    def test_empty_text(self):
        d = extract_pdf(self.data, 2, 1)
        self.assertFalse(d["text_available"])
        self.assertIn("OCR", d["text_notice"])
        self.assertEqual(d["next_page"], 3)

    def test_cyrillic(self):
        d = extract_pdf(_sample(labels=("ABC",)))
        self.assertEqual(d["pages"][0]["text"], "Акт")

    def test_truncated_last_page(self):
        d = extract_pdf(self.data, 4, 1, 5)
        self.assertTrue(d["truncated"])
        self.assertTrue(d["pages"][0]["truncated"])
        self.assertEqual(d["pages"][0]["text"], "Order")
        self.assertEqual(d["retry_page"], 4)
        self.assertIsNone(d["next_page"])

    def test_budget_across_pages(self):
        d = extract_pdf(self.data, 1, 4, 11)
        self.assertEqual(d["retry_page"], 3)
        self.assertEqual(d["next_page"], 4)
        self.assertEqual(sum(len(p["text"]) for p in d["pages"]), 11)

    def test_bad_responses(self):
        with self.assertRaisesRegex(ValueError, "Страница 5"):
            extract_pdf(self.data, 5)
        with self.assertRaisesRegex(ValueError, "прочитать PDF"):
            extract_pdf(b"%PDF-1.7\nINVALID\n%%EOF")
        with self.assertRaisesRegex(ValueError, "зашифрован"):
            extract_pdf(_sample(encrypted=True))

    def test_invalid_input_is_not_submitted(self):
        with patch("kad_pdf.subprocess.run") as run:
            for args in [
                ("file.pdf",),
                (b"",),
                (b"<html>CAPTCHA</html>",),
                (self.data, False),
                (self.data, 0),
                (self.data, 1, 11),
                (self.data, 1, 1, 40001),
                (b"%PDF-" + bytes(25 * 1024**2),),
            ]:
                with self.assertRaises(ValueError):
                    extract_pdf(*args)
            run.assert_not_called()

    def test_timeout(self):
        with patch("kad_pdf.subprocess.run", side_effect=subprocess.TimeoutExpired("worker", 12)):
            with self.assertRaisesRegex(ValueError, "время"):
                extract_pdf(self.data)


if __name__ == "__main__":
    unittest.main()
