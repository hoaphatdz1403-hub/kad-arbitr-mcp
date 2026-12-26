"""Timeout handling uses the same response bytes. No network or file input."""

import subprocess
import unittest
from unittest.mock import patch

from kad_pdf import extract_pdf


class SandboxTimeout(unittest.TestCase):
    data = b"%PDF-example"
    timeout = subprocess.TimeoutExpired("worker", 45)

    def test_cold_start(self):
        ok = subprocess.CompletedProcess([], 0, stdout=b'{"pages":[]}')
        with patch("kad_pdf.subprocess.run", side_effect=[self.timeout, ok]) as run:
            self.assertEqual(extract_pdf(self.data)["size_bytes"], len(self.data))
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            self.assertIs(call.kwargs["input"], self.data)
            self.assertEqual(call.kwargs["timeout"], 45)

    def test_persistent_timeout(self):
        with patch("kad_pdf.subprocess.run", side_effect=self.timeout) as run:
            with self.assertRaisesRegex(ValueError, "Превышено время"):
                extract_pdf(self.data)
        self.assertEqual(run.call_count, 2)

    def test_invalid_content_not_retried(self):
        with patch("kad_pdf.subprocess.run", return_value=subprocess.CompletedProcess(
            [], 0, stdout=b'{"error":"broken"}'
        )) as run:
            with self.assertRaisesRegex(ValueError, "broken"):
                extract_pdf(self.data)
        run.assert_called_once()
