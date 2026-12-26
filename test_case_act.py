"""Integrated offline checks of both complete-document delivery paths."""

import base64
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from pathlib import Path
from kad_client import Client
from kad_types import KadError
from test_chrome import CASE, URL
from test_pdf import _sample

CARD = "https://kad.arbitr.ru/Card/" + URL.split("/")[5]
RESPONSE = dict(
    number=CASE,
    card=CARD,
    document=URL,
    source=URL.replace("Kad/PdfDocument", "Document/Pdf"),
    act_count=1,
    event_date="15.06.2024",
)


class Act(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.data = _sample(labels=("A40-123/2024", "Page two"))
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("kad_client.BASE", self.folder))
        self.live = self.enterContext(
            patch(
                "kad_client.browser",
                AsyncMock(return_value=RESPONSE | dict(bytes=base64.b64encode(self.data).decode())),
            )
        )
        self.api = Client()

    async def test_direct_pipeline(self):
        result = await self.api.call("kad_case_act", {"case_number": CASE, "first_page": 2})
        self.live.assert_awaited_once_with(dict(mode="case_act", case_number=CASE, page=1, act_index=1))
        self.assertEqual(result["provider"], "electron")
        self.assertEqual(result["matching_pages"], [1])
        self.assertTrue(result["case_match"])
        self.assertEqual(result["pages"][0]["text"], "Page two")
        self.assertEqual(Path(result["saved_path"]).read_bytes(), self.data)

    async def test_wrong_link(self):
        self.live.return_value["source"] = URL.replace("22222222", "33333333")
        with self.assertRaises(KadError) as e:
            await self.api.call("kad_case_act", {"case_number": CASE})
        self.assertEqual(e.exception.code, "origin_mismatch")
        self.assertFalse((self.folder / "pdf").exists())

    async def test_wrong_position(self):
        with self.assertRaises(KadError) as e:
            await self.api.call(
                "kad_case_act",
                {"case_number": CASE, "act_index": 2, "chrome": dict(card=CARD, url=URL, act_count=1)},
            )
        self.assertEqual(e.exception.code, "act_unavailable")
        self.live.assert_not_called()

    async def test_active_chrome(self):
        with patch("kad_chrome.receive", return_value=(self.data, URL)) as handoff:
            r = await self.api.call(
                "kad_case_act", {"case_number": CASE, "chrome": dict(card=CARD, url=URL, act_count=2)}
            )
            handoff.assert_called_once_with(URL, CASE)
        self.live.assert_not_called()
        self.assertEqual(r["provider"], "chrome")
        again = await self.api.call("kad_read_document", {"url": URL, "saved_sha256": r["saved_sha256"]})
        self.assertEqual(again["sha256"], r["sha256"])
        self.assertEqual(r["pages"], again["pages"])
