"""Offline recovery tests. Only the browser transport and clock are synthetic."""

import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import kad_batch as batch
from kad_types import KadError
from test_batch import CARD, CASE, KEY, index, link, pdf


def progress(phase):
    return dict(type="progress", phase=phase)


def start(*packets):
    return [progress("search"), progress("card"), progress("chronology"),
            dict(index(), provider="webkit"), *packets]


def resume(*packets):
    return [progress("search"), progress("card"), *packets]


def error(code, phase="download"):
    return dict(type="error", code=code, phase=phase)


def unavailable(n, code="network_error"):
    return dict(type="unavailable", index=n, code=code)


def end(count):
    return dict(type="end", count=count)


def request(*indices):
    return dict(card=CARD, documents=[dict(index=n, url=link(n)["url"]) for n in indices])


class RecoveryTests(unittest.TestCase):
    def replay(self, *sessions, elapsed=0):
        """Run the real worker and both stream consumers with an empty private run."""
        self.requests = []
        self.sleeps = []

        def browser(out, state, remaining, seconds):
            self.requests.append(None if remaining is None else
                                 json.loads(batch.resume_request(state, remaining)))
            packets = sessions[len(self.requests) - 1]
            stream = io.BytesIO(b"".join(json.dumps(p).encode() + b"\n" for p in packets))
            if remaining is None:
                batch.consume(out, state, stream)
            else:
                batch.consume_resume(out, state, stream, remaining)
            clock.monotonic.return_value += elapsed

        def sleep(seconds):
            self.sleeps.append(seconds)
            clock.monotonic.return_value += seconds

        with TemporaryDirectory() as tmp, patch.object(batch, "ROOT", Path(tmp)), \
                patch.object(batch, "browser_session", browser), patch.object(batch, "time") as clock:
            clock.monotonic.return_value = 0
            clock.sleep.side_effect = sleep
            out = Path(tmp) / KEY
            out.mkdir(mode=0o700)
            (out / ".active").touch()
            mask = os.umask(0o077)
            try:
                batch.worker(out, CASE)
            finally:
                os.umask(mask)
            result = batch.status(KEY)
            self.assertEqual(len(self.requests), len(sessions))
            return result

    def test_resume_after_html_preserves_confirmed_pairs_and_index(self):
        result = self.replay(
            start(pdf(1), pdf(2), error("unexpected_html")),
            resume(pdf(3), pdf(4), end(2)),
        )
        self.assertEqual(self.requests, [None, request(3, 4)])
        self.assertEqual(self.sleeps, [batch.BACKOFF[0]])
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["complete"])
        self.assertEqual(result["read"], 4)
        self.assertEqual(result["references"], 7)
        self.assertEqual(result["events_file"], "events.json")
        self.assertEqual([d["browser_session"] for d in result["documents"]], [1, 1, 2, 2])
        recovery, = result["recoveries"]
        self.assertEqual(recovery["reason"], "unexpected_html")
        self.assertEqual((recovery["next_index"], recovery["remaining"]), (3, 2))

    def test_earlier_network_failure_retried_after_interrupted_tail(self):
        result = self.replay(
            start(unavailable(1), pdf(2), error("unexpected_html")),
            resume(unavailable(3, "document_unavailable"), pdf(4), end(2)),
            resume(pdf(1), end(1)),
        )
        self.assertEqual(self.requests, [None, request(3, 4), request(1)])
        self.assertEqual([r["reason"] for r in result["recoveries"]],
                         ["unexpected_html", "network_error"])
        docs = result["documents"]
        self.assertEqual([d["browser_session"] for d in docs], [3, 1, 2, 2])
        self.assertEqual(docs[0]["retries"], 1)
        self.assertNotIn("code", docs[0])
        self.assertEqual(docs[2]["code"], "document_unavailable")
        self.assertEqual(result["read"], 3)
        self.assertFalse(result["complete"])

    def test_network_failure_has_two_retries_per_document(self):
        result = self.replay(
            start(unavailable(1), unavailable(2, "invalid_pdf"), unavailable(3),
                  unavailable(4, "document_too_large"), end(4)),
            resume(unavailable(1), pdf(3), end(2)),
            resume(unavailable(1), end(1)),
        )
        self.assertEqual(self.requests, [None, request(1, 3), request(1)])
        self.assertEqual(result["status"], "partial")
        self.assertFalse(result["complete"])
        first = result["documents"][0]
        self.assertEqual((first["status"], first["code"], first["retries"]),
                         ("rejected", "network_error", 2))

    def test_stalled_search_has_bounded_backoff(self):
        failure = [error("network_error", "search")]
        result = self.replay(*([failure] * (len(batch.BACKOFF) + 1)))
        self.assertEqual(self.sleeps, list(batch.BACKOFF))
        self.assertTrue(all(r is None for r in self.requests))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["code"], "network_error")
        self.assertFalse(result["complete"])

    def test_session_limit_applies_even_with_progress(self):
        with patch.object(batch, "MAX_SESSIONS", 2):
            result = self.replay(start(pdf(1), error("network_error")),
                                 resume(pdf(2), error("network_error")))
        self.assertEqual(self.requests, [None, request(2, 3, 4)])
        self.assertEqual(len(self.sleeps), 1)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["code"], "network_error")
        self.assertEqual(result["read"], 2)
        self.assertFalse(result["complete"])

    def test_deadline_forbids_another_retry(self):
        result = self.replay(start(*(unavailable(n) for n in range(1, 5)), end(4)), elapsed=7199)
        self.assertEqual(result["code"], "timeout")
        self.assertEqual(self.sleeps, [])
        self.assertFalse(result["complete"])

    def test_gate_and_rate_limit_stop_initial_and_resumed_sessions(self):
        for code in ("verification_required", "limited"):
            for sessions in (
                [[error(code, "search")]],
                [start(unavailable(1), error(code))],
                [start(pdf(1), error("network_error")), resume(error(code))],
            ):
                with self.subTest(code=code, sessions=len(sessions)):
                    result = self.replay(*sessions)
                    self.assertEqual(result["code"], code)
                    self.assertEqual(len(self.sleeps), len(sessions) - 1)
                    self.assertFalse(result["complete"])

    def test_html_during_search_is_terminal(self):
        result = self.replay([error("unexpected_html", "search")])
        self.assertEqual(result["code"], "unexpected_html")
        self.assertEqual(self.sleeps, [])
        self.assertFalse(result["complete"])

    def test_resume_requires_search_card_original_indices_and_exact_end(self):
        first = start(pdf(1), pdf(2), pdf(3), error("unexpected_html"))
        last = pdf(4)
        for packets, code, read in (
            ([progress("card"), last, end(1)], "unconfirmed", 3),
            ([progress("search"), last, end(1)], "unconfirmed", 3),
            (resume(dict(last, index=1), end(1)), "page_gap", 3),
            (resume(last), "browser_error", 4),
            (resume(last, end(4)), "incomplete", 4),
        ):
            with self.subTest(code=code, read=read):
                result = self.replay(first, packets)
                self.assertEqual(self.requests, [None, request(4)])
                self.assertEqual(result["code"], code)
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["read"], read)
                self.assertFalse(result["complete"])

    def test_resume_request_requires_live_pending_documents_in_order(self):
        state = batch.catalogue(index(), CASE)
        a, b, c, d = state["documents"]
        b["status"] = "read"
        self.assertEqual(json.loads(batch.resume_request(state, [a, c])), request(1, 3))
        for docs in ([], [dict(a)], [b], [c, a], [a, a]):
            with self.subTest(indices=[doc["index"] for doc in docs]), self.assertRaises(KadError):
                batch.resume_request(state, docs)
        for url in (link(1)["url"], link(4, case=999)["url"],
                    d["url"].replace("kad.arbitr.ru", "example.org")):
            d["url"] = url
            with self.subTest(url=url), self.assertRaises(KadError):
                batch.resume_request(state, [d])
