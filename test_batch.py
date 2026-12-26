"""End-to-end consumer tests for synthetic browser message streams. No browser or archive."""

import base64
from hashlib import sha256
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import UUID

import kad_batch as batch
from kad_types import KadError
from test_pdf import _sample


CASE = "А00-765432/2020"
HEAD = "A00-765432/20"
CARD = f"https://kad.arbitr.ru/Card/{UUID(int=123)}"
KEY = "a5" * 16


def link(doc, row=1, date="02.02.2022", case=123):
    # Distinct documents can have exactly the same filename and date in KAD.
    filename = "A00-765432-2020_20220202_Opredelenie.pdf"
    url = f"https://kad.arbitr.ru/Kad/PdfDocument/{UUID(int=case)}/{UUID(int=doc)}/{filename}"
    return dict(row=row, date=date, title="Определение", url=url)


def index():
    return dict(
        type="index",
        number=CASE,
        card=CARD,
        provider="synthetic",
        instances=2,
        pages=[
            dict(instance=1, page=1, events=2, links=[link(1), link(2, row=2)]),
            dict(instance=1, page=2, events=2, links=[link(2), link(3, 2, "01.02.2022")]),
            dict(instance=2, page=1, events=1, links=[link(1)]),
        ],
        headers=[dict(instance=1, **link(2)), dict(instance=2, **link(4))],
    )


def pdf(n, *labels):
    raw = _sample(labels=labels or (f"{HEAD} order {n}", "Ruling " * 60))
    source = link(n)["url"].replace("/Kad/PdfDocument/", "/Document/Pdf/") + "?isAddStamp=True"
    return dict(
        type="pdf",
        index=n,
        source=source,
        fresh=True,
        http_status=200,
        size=len(raw),
        sha256=sha256(raw).hexdigest(),
        bytes=base64.b64encode(raw).decode("ascii"),
    )


def stream():
    return [index(), *(pdf(n) for n in range(1, 5)), dict(type="end", count=4)]


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / KEY
        self.out.mkdir(mode=0o700)
        (self.out / ".active").touch()
        setting = patch.object(batch, "ROOT", self.root)
        setting.start()
        self.addCleanup(setting.stop)

    def consume(self, packets):
        data = io.BytesIO(b"".join((json.dumps(x) + "\n").encode("utf-8") for x in packets))
        # The real worker runs in a dedicated process and sets a private umask.
        mask = os.umask(0o077)
        try:
            with patch.object(batch, "run_browser", lambda out, state: batch.consume(out, state, data)):
                batch.worker(self.out, CASE)
        finally:
            os.umask(mask)
        return batch.status(KEY)

    def test_unique_documents_across_pages_headers_and_instances(self):
        info = batch.catalogue(index(), CASE)
        self.assertEqual(info["event_count"], 5)
        self.assertEqual(info["instances"], 2)
        self.assertEqual(info["references"], 7)
        self.assertEqual(info["documents_found"], 4)
        docs = info["documents"]
        self.assertEqual([d["document_id"] for d in docs], [str(UUID(int=i)) for i in range(1, 5)])
        self.assertEqual([len(d["positions"]) for d in docs], [2, 3, 1, 1])
        self.assertEqual(docs[0]["positions"][0]["date"], docs[1]["positions"][0]["date"])
        self.assertNotEqual(docs[1]["positions"][0]["date"], docs[2]["positions"][0]["date"])
        self.assertEqual(docs[1]["positions"][1]["page"], 2)
        self.assertTrue(docs[1]["positions"][-1]["header"])
        self.assertTrue(docs[3]["positions"][0]["header"])

    def test_instance_labels_stay_in_card_order(self):
        packet = index()
        packet["labels"] = ["Кассация", "Первая инстанция"]
        self.assertEqual(batch.catalogue(packet,CASE)["instance_labels"], packet["labels"])
        packet["labels"].pop()
        with self.assertRaises(KadError):
            batch.catalogue(packet,CASE)

    def test_page_gap_or_incomplete_instancing(self):
        for dropped in (0, 2):
            packet = index()
            packet["pages"].pop(dropped)
            with self.assertRaises(KadError) as exc:
                batch.catalogue(packet, CASE)
            self.assertEqual(exc.exception.code, "page_gap")
        for num in (1, 3):
            packet = index()
            packet["pages"][1]["page"] = num
            with self.assertRaises(KadError) as exc:
                batch.catalogue(packet, CASE)
            self.assertEqual(exc.exception.code, "page_gap")

    def test_index_must_match_requested_case_and_card(self):
        packet = index()
        packet["number"] = "А00-123/2020"
        with self.assertRaises(KadError) as exc:
            batch.catalogue(packet, CASE)
        self.assertEqual(exc.exception.code, "mismatch")
        packet = index()
        packet["pages"][1]["links"][0] = link(2, case=124)
        with self.assertRaises(KadError) as exc:
            batch.catalogue(packet, CASE)
        self.assertEqual(exc.exception.code, "invalid_document")

    def test_foreign_document_or_case_after_redirect(self):
        for bad in [link(2), link(1, case=124)]:
            state = dict(case_number=CASE)
            msg = dict(pdf(1), source=bad["url"])
            f = io.BytesIO((json.dumps(index()) + "\n" + json.dumps(msg) + "\n").encode())
            with self.assertRaises(KadError) as exc:
                batch.consume(self.out, state, f)
            self.assertEqual(exc.exception.code, "origin_mismatch")
            self.assertFalse((self.out / "PDF").exists())

    def test_hash_size_status_or_cache_fails_before_save(self):
        for field, value, code in (
            ("sha256", "0" * 64, "invalid_pdf"),
            ("size", 1, "invalid_pdf"),
            ("http_status", 304, "unconfirmed"),
            ("fresh", False, "unconfirmed"),
            ("index", 2, "page_gap"),
        ):
            with self.subTest(field=field):
                doc = batch.catalogue(index(), CASE)["documents"][0]
                msg = pdf(1)
                msg[field] = value
                with self.assertRaises(KadError) as exc:
                    batch.record(self.out, CASE, doc, msg)
                self.assertEqual(exc.exception.code, code)
                self.assertFalse((self.out / "PDF").exists())

    def test_success_and_readback_in_chunks(self):
        packets = stream()
        packets[2] = pdf(2, HEAD, "X" * 31500)
        result = self.consume(packets)
        self.assertEqual(result["run_id"], KEY)
        self.assertTrue(result["complete"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["archive_access_attempts"], 0)
        self.assertEqual(result["downloaded"], 4)
        self.assertEqual(result["read"], 4)
        self.assertEqual(result["pdf_pages"], 8)
        self.assertEqual(result["short_forms"], [])
        self.assertEqual(result["documents_found"], 4)
        for row in result["documents"]:
            self.assertTrue(row["fresh"])
            self.assertEqual(row["status"], "read")
            original = (self.out / row["pdf"]).read_bytes()
            self.assertEqual(sha256(original).hexdigest(), packets[row["index"]]["sha256"])
        page1 = batch.status(KEY, limit=2)
        self.assertEqual(page1["next_offset"], 2)
        page2 = batch.status(KEY, offset=page1["next_offset"], limit=2)
        self.assertIsNone(page2["next_offset"])
        self.assertEqual(page1["documents"] + page2["documents"], result["documents"])
        first = batch.status(KEY, doc_index=2)
        second = batch.status(KEY, doc_index=2, offset=first["next_offset"])
        self.assertEqual(first["next_offset"], 30000)
        self.assertIsNone(second["next_offset"])
        body = (self.out / first["document"]["txt"]).read_text()
        self.assertEqual(first["text"] + second["text"], body)
        self.assertEqual(len(first["document"]["positions"]), 3)

    def test_missing_end_despite_all_files(self):
        result = self.consume(stream()[:-1])
        self.assertEqual(result["downloaded"], 4)
        self.assertEqual(result["read"], 4)
        self.assertFalse(result["complete"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["code"], "browser_error")

    def test_end_count_and_retrieval_integrity(self):
        packets = stream()
        packets[-1]["count"] = 3
        result = self.consume(packets)
        self.assertEqual(result["code"], "incomplete")
        self.assertFalse(result["complete"])
        path = self.out / result["documents"][0]["txt"]
        path.write_text("changed")
        with self.assertRaises(KadError) as exc:
            batch.status(KEY, doc_index=1)
        self.assertEqual(exc.exception.code, "invalid_local_copy")

    def test_wrong_case_in_text_incomplete_and_unavailable_pdf(self):
        packets = stream()
        packets[1] = pdf(1, "A00-765432/2021")
        packets[2] = pdf(2, HEAD, "")
        packets[3] = dict(type="unavailable", index=3, code="document_unavailable")
        result = self.consume(packets)
        self.assertEqual(result["status"], "partial")
        self.assertFalse(result["complete"])
        self.assertEqual(result["read"], 1)
        self.assertEqual(result["downloaded"], 2)
        docs = result["documents"]
        self.assertEqual([x["status"] for x in docs], ["rejected", "incomplete", "rejected", "read"])
        self.assertEqual(docs[0]["code"], "case_not_confirmed")
        self.assertEqual(docs[2]["code"], "document_unavailable")
        self.assertIn("скан", batch.status(KEY, doc_index=2)["text"])
        with self.assertRaises(KadError) as exc:
            batch.status(KEY, doc_index=3)
        self.assertEqual(exc.exception.code, "document_unavailable")

    def test_stop_on_site_verification(self):
        result = self.consume([index(), dict(type="error", code="verification_required"), pdf(1)])
        self.assertEqual(result["code"], "verification_required")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["downloaded"], 0)
        self.assertFalse(result["complete"])

    def test_invalid_and_unknown_run_ids(self):
        for key in ("../" + KEY, KEY.upper(), None, KEY[:-1]):
            with self.assertRaises(KadError) as exc:
                batch.status(key)
            self.assertEqual(exc.exception.code, "invalid_arguments")
        with self.assertRaises(KadError) as exc:
            batch.status("b" * 32)
        self.assertEqual(exc.exception.code, "unknown_run")

    def test_no_archived_inputs_in_worker(self):
        import subprocess, sys

        # Install the real process-wide audit hook in an isolated test child.
        probe = """
import sys
from pathlib import Path
import kad_batch as b
base,out = map(Path, sys.argv[1:])
b.BASE=base
b.ROOT=base
audit={"blocked_archive_access":0}
b.enforce_fresh(out,audit)
for path in [base/"pdf"/"old.pdf",base/"older"/"manifest.json",base.parent/"fake-document.txt",base.parent/"other.pdf"]:
    try:
        path.read_bytes()
    except PermissionError:
        pass
    else:
        raise AssertionError("external input permitted")
assert audit["blocked_archive_access"]==4
assert (out/".active").read_bytes()==b""
"""
        subprocess.run(
            [sys.executable, "-B", "-c", probe, str(self.root), str(self.out)],
            cwd=Path(batch.__file__).resolve().parent,
            check=True,
        )
