import unittest
from unittest.mock import patch, AsyncMock
from kad_client import Client
from kad_types import KadError, ROOT
from test_client import CARD, NUMBER, UID, OTHER, ACT

VIEW = dict(
    source=CARD,
    number=NUMBER,
    status="Тест",
    page=1,
    last_page=3,
    rows=[["05.04.2024", "Тест", ACT, "06.04.2024"], ["", "Запись"]],
)


class ViewTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = Client()
        self.loader = self.enterContext(
            patch("kad_client.browser", AsyncMock(side_effect=AssertionError()))
        )

    async def asyncTearDown(self):
        self.loader.assert_not_called()

    async def test_search(self):
        view = {
            "source": ROOT + "/",
            "page": 1,
            "rows": [[NUMBER, CARD, "01.04.2024", "Суд"]],
            "total": 1,
        }
        r = await self.client.call("kad_search", {"case_number": NUMBER, "browser_view": view})
        self.assertEqual(r["cases"][0]["case_id"], UID)
        self.assertFalse(r["complete"])
        self.assertEqual(r["mode"], "browser_view")
        with self.assertRaises(KadError):
            await self.client.call(
                "kad_search", {"case_number": NUMBER, "date_to": "2023-12-31", "browser_view": view}
            )

    async def test_card_and_events(self):
        a = {"case": NUMBER, "browser_view": VIEW}
        c = await self.client.call("kad_get_case", a)
        self.assertEqual(c["case_id"], UID)
        self.assertFalse(c["complete"])
        r = await self.client.call("kad_list_events", a)
        self.assertEqual(r["next_page"], 2)
        self.assertNotIn("retrieved_at", r)
        self.assertEqual(r["events"][1]["date"], "")
        r = await self.client.call("kad_list_documents", a)
        self.assertEqual(r["count"], 1)
        self.assertEqual(r["documents"][0]["published"], "06.04.2024")
        self.assertEqual(r["documents"][0]["date"], "05.04.2024")

    async def test_reject_bad_views(self):
        for v in (
            {"number": NUMBER.replace("2024", "2025")},
            {"page": 2},
            {"status": "Я не робот"},
            {"rows": [["01.02.2024", "Тест", ACT.replace(UID, OTHER)]]},
            {"rows": [["32.02.2024", "Тест"]]},
            {"status": "<script>"},
        ):
            with self.assertRaises(KadError):
                await self.client.call("kad_list_events", {"case": NUMBER, "browser_view": VIEW | v})
