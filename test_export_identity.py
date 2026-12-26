"""Offline tests using synthetic streams, no browser or external files."""

import csv
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import kad_batch as batch
from test_batch import CASE, KEY, stream
from tools import export_batch as release


class ExportTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / KEY
        self.out.mkdir(mode=0o700)
        (self.out / ".active").touch()
        self.dest = self.root / "result"
        self.events = self.out / "events.json"
        packets = stream()
        packets[0].update(provider="webkit", labels=["Первый", "Второй"])
        for p in packets[0]["pages"]:
            last = 2 if p["instance"] == 1 else 1
            p.update(
                entries=[f'Строка {p["page"]}/{n}' for n in range(p["events"])],
                numbers=[1, 2] if last == 2 else [],
            )
            if p["page"] == last:
                p["end"] = dict(
                    visited=last, witnessed=last - 1, stable=False, petition=False, abbreviated=False
                )
        data = io.BytesIO(b"".join((json.dumps(x) + "\n").encode() for x in packets))
        mask = os.umask(0o077)
        try:
            with patch.object(batch, "run_browser", lambda out, state: batch.consume(out, state, data)):
                batch.worker(self.out, CASE)
        finally:
            os.umask(mask)
        self.manifest = self.out / "manifest.json"
        self.m = json.loads(self.manifest.read_bytes())
        self.assertTrue(self.m["complete"])

    def test_verified_export_auto_and_external_report(self):
        result = release.export(self.out, None, self.dest)
        stats = self.dest / "Проверка.json"
        self.assertEqual(json.loads(stats.read_bytes()), release.check(self.dest, {}))
        with ZipFile(result["zip"]) as z:
            self.assertEqual(self.events.read_bytes(), z.read("events.json"))
            self.assertEqual(stats.read_bytes(), z.read("Проверка.json"))
            html = z.read("index.html").decode()
            self.assertIn('href="events.json"', html)
            self.assertIn("Ruling", html)
            self.assertIn("unknown", html)
        release.export(self.out, stats, self.root / "second")
        bad = self.root / "bad.json"
        bad.write_text('{"ok":true}')
        with self.assertRaisesRegex(release.Invalid, "check_report_mismatch"):
            release.export(self.out, bad, self.root / "third")

    def test_event_integrity_before_verification(self):
        prior = self.root / "copy"
        self.events.rename(prior)
        with patch.object(release, "check") as check:
            with self.assertRaises(OSError):
                release.export(self.out, None, self.dest)
            self.events.symlink_to(prior)
            with self.assertRaises(OSError):
                release.export(self.out, None, self.dest)
            self.events.unlink()
            self.events.write_bytes(prior.read_bytes() + b" ")
            with self.assertRaisesRegex(release.Invalid, "events_hash"):
                release.export(self.out, None, self.dest)
            self.m["events_file"] = "../copy"
            self.manifest.write_text(json.dumps(self.m))
            with self.assertRaisesRegex(release.Invalid, "invalid_events_path"):
                release.export(self.out, None, self.dest)
            check.assert_not_called()
        self.assertFalse(self.dest.exists())
        self.assertFalse(self.dest.with_suffix(".zip").exists())

    def test_labels_and_links(self):
        stats = release.check(self.out, {})
        states = ["mixed", "mismatch", "match", "unknown"]
        for doc, state in zip(self.m["documents"], states):
            doc["identity"] = state
        self.m["identity"]["debtor"] = "<script>malicious()</script>"
        html = release.html_index(self.m, stats).decode()
        self.assertNotIn("<script>malicious()", html)
        for n in (1, 2):
            self.assertIn(f'href="#doc-{n:04d}"', html)
            self.assertIn(f'href="PDF/{n:04d}.pdf">Сверить с PDF', html)
        self.assertNotIn('href="#doc-0004"', html)
        rows = csv.DictReader(io.StringIO(release.spreadsheet(self.m).decode("utf-8-sig")), delimiter=";")
        self.assertEqual([row["identity"] for row in rows], states)

    def test_legacy_without_events_or_identity(self):
        for key in ("connector_version", "events_file", "events_sha256", "identity"):
            self.m.pop(key)
        for d in self.m["documents"]:
            for key in ("identity", "review_required", "exclude_from_findings"):
                d.pop(key)
        self.manifest.write_text(json.dumps(self.m))
        self.events.unlink()
        release.export(self.out, None, self.dest)
        html = (self.dest / "index.html").read_text()
        self.assertNotIn('href="events.json"', html)
        self.assertIn('data-identity="unknown"', html)


if __name__ == "__main__":
    unittest.main()
