"""Only synthetic KAD stream messages and in-memory PDFs, never an existing run."""

from hashlib import sha256
import json
import unittest

import test_batch
from tools.check_batch_run import Invalid, check


class EventsAuditTests(unittest.TestCase):
    def setUp(self):
        fixture = test_batch.BatchTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        packets = test_batch.stream()
        packet = packets[0]
        packet["provider"] = "webkit"
        first, second, third = packet["pages"]
        first.update(entries=["Строка 1", "Строка 2"], numbers=[1, 2])
        # One occurrence repeated at the same row must not be lost in a set.
        first["links"].insert(1, first["links"][0].copy())
        second.update(
            entries=["Строка 3", "Строка 4"],
            numbers=[1, 2],
            end=dict(visited=2, witnessed=1, abbreviated=False, stable=True, petition=False),
        )
        third.update(
            entries=["Строка 5"],
            numbers=[],
            end=dict(visited=1, witnessed=0, abbreviated=False, stable=False, petition=False),
        )
        self.assertTrue(fixture.consume(packets)["complete"])
        self.out = fixture.out
        self.events = self.out / "events.json"
        self.manifest = self.out / "manifest.json"
        self.data = json.loads(self.manifest.read_bytes())

    def save(self, pages=None):
        if pages is not None:
            raw = json.dumps(pages).encode()
            self.events.write_bytes(raw)
            self.data["events_sha256"] = sha256(raw).hexdigest()
        self.manifest.write_text(json.dumps(self.data))

    def test_complete_report_and_header_exclusion(self):
        report = check(self.out, {})
        self.assertEqual(report["events_sha256"], sha256(self.events.read_bytes()).hexdigest())
        self.assertEqual(report["references"], 8)
        self.assertEqual(report["event_links"], 6)
        self.assertEqual(report["events"], 5)
        self.assertEqual(report["identity"], self.data["identity"])
        self.assertEqual(report["identity"]["counts"], {"unknown": 4})

    def test_hash_and_missing_marker(self):
        self.events.write_bytes(self.events.read_bytes() + b" ")
        with self.assertRaisesRegex(Invalid, "events_hash"):
            check(self.out, {})
        self.data.pop("events_file")
        self.data.pop("events_sha256")
        self.events.unlink()
        self.save()
        with self.assertRaisesRegex(Invalid, "events_file"):
            check(self.out, {})

    def test_changed_positions_despite_same_counts_and_new_hash(self):
        original = self.events.read_bytes()
        for change in (
            dict(row=2), dict(url=test_batch.link(2)["url"]),
            dict(date="03.02.2022"), dict(title="Иное"), dict(published="Изменено"),
        ):
            with self.subTest(change=change):
                pages = json.loads(original)
                pages[0]["links"][1].update(change)
                self.save(pages)
                with self.assertRaisesRegex(Invalid, "event_positions"):
                    check(self.out, {})

    def test_invalid_boundaries_or_captions(self):
        original = self.events.read_bytes()
        for change, reason in (
            (dict(entries=["Нет второй"]), "event_entries"),
            (dict(entries=["", "2"]), "event_entries"),
            (dict(entries=["1" * 851, "2"]), "event_entries"),
            (dict(page=2), "events_page_mismatch"),
            (dict(numbers=[1, 2, 3]), "event_pager"),
            (dict(end={}), "premature_end"),
        ):
            with self.subTest(reason=reason):
                pages = json.loads(original)
                pages[0].update(change)
                self.save(pages)
                with self.assertRaisesRegex(Invalid, reason):
                    check(self.out, {})
        pages = json.loads(original)
        pages[1]["end"]["visited"] = 1
        self.save(pages)
        with self.assertRaisesRegex(Invalid, "event_end"):
            check(self.out, {})

    def test_identity_recomputed_for_documents_and_summary(self):
        doc = self.data["documents"][0]
        for key, value in (("identity", "match"), ("review_required", True),
                           ("exclude_from_findings", 0)):
            with self.subTest(key=key):
                old, doc[key] = doc[key], value
                self.save()
                with self.assertRaisesRegex(Invalid, "document_identity"):
                    check(self.out, {})
                doc[key] = old
        self.data["identity"]["review_indices"] = [1]
        self.save()
        with self.assertRaisesRegex(Invalid, "identity_summary"):
            check(self.out, {})

    def test_abbreviated_pager_with_full_final_page(self):
        pages = json.loads(self.events.read_bytes())
        pages[1].pop("end")
        for page in pages[:2]:
            page["numbers"] = list(range(1, 9))
        for j in range(3, 9):
            entries = [f"Событие {j}/{n}" for n in range(30)]
            pages.insert(-1, dict(instance=1, page=j, events=30, links=[],
                                  entries=entries, numbers=list(range(1, 9))))
            self.data["chronology"].insert(
                -1, dict(instance=1, page=j, events=30, links=0, documents=0)
            )
            self.data["event_count"] += 30
        final = pages[-2]
        final["numbers"] = [1, 2, 6, 7, 8]
        final["entries"][-1] = "Заявление о признании должника банкротом"
        final["end"] = dict(
            visited=8, witnessed=7, abbreviated=True, stable=True, petition=True
        )
        self.save(pages)
        self.assertEqual(check(self.out, {})["chronology_pages"], 9)
        final["entries"][-1] = "Другое событие"
        final["end"]["petition"] = False
        self.save(pages)
        with self.assertRaisesRegex(Invalid, "event_full_end"):
            check(self.out, {})

    def test_legacy_run_without_new_fields(self):
        for key in ("connector_version", "events_file", "events_sha256", "identity"):
            self.data.pop(key)
        for doc in self.data["documents"]:
            for key in ("identity", "review_required", "exclude_from_findings"):
                doc.pop(key)
        self.events.unlink()
        self.save()
        report = check(self.out, {})
        self.assertTrue(report["ok"])
        self.assertNotIn("events_sha256", report)
        self.assertNotIn("identity", report)
