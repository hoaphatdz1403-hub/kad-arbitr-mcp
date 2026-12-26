"""Synthetic KAD responses only. No Electron, sockets, or existing cases needed."""

from copy import deepcopy
import unittest
from unittest.mock import AsyncMock, patch

import kad_client as client
from kad_types import (
    ROOT,
    KadError,
    card_id,
    card_url,
    check_view,
    clean,
    normalize,
    pdf_url,
    search_args,
)

UID = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
NUMBER = "А999-88888888/2024"
CARD = ROOT + "/Card/" + UID
ACT = ROOT + "/Kad/PdfDocument/" + UID + "/" + OTHER + "/Test_01.pdf"
FILTER = {"case_number": NUMBER, "page": 1}
ROW = {"href": CARD, "label": NUMBER, "cells": ["01.04.2024 " + NUMBER, "Учебный суд", "Альфа", "Бета"]}
CASE = {
    "number": NUMBER,
    "status": "Учебный пример",
    "source": CARD,
    "events": [
        {"date": "02.04.2024", "documents": [{"url": ACT, "title": "Акт"}]},
        {"date": "03.04.2024", "documents": []},
    ],
    "instances": [{"documents": [{"url": ACT, "title": "Акт"}]}],
}


class Inputs(unittest.TestCase):
    def reject(self, code, fn, *args):
        with self.assertRaises(KadError) as err:
            fn(*args)
        self.assertEqual(code, err.exception.code)

    def test_normalized_number_and_participant(self):
        self.assertEqual(normalize(" A999 — 88888888/24 "), NUMBER)
        self.assertEqual(clean("Учебный\u200b  \n пример"), "Учебный пример")
        self.assertEqual(
            search_args({"participant": "  Учебный  пример "}),
            {"participant": "Учебный пример", "page": 1},
        )
        for size in (10, 12, 13, 15):
            digits = "0" * size
            self.assertEqual(search_args({"participant": digits})["participant"], digits)

    def test_required_filters_and_calendar(self):
        self.reject("missing_filter", search_args, {})
        self.reject("missing_filter", search_args, {"date_from": "2024-01-01"})
        for value in (" ", "12345", "https://example.invalid", "<учебный>", "а" * 161):
            self.reject("invalid_participant", search_args, {"participant": value})
        for value in ("", NUMBER + " мусор", "A999-1/123", "A/24"):
            self.reject("invalid_case", normalize, value)
        for opts in (
            {"date_to": "2023-02-29"},
            {"date_to": "20240101"},
            {"date_from": "2024-02-29", "date_to": "2024-02-28"},
        ):
            self.reject("invalid_date", search_args, FILTER | opts)
        self.assertEqual(search_args(FILTER | {"date_to": "2024-02-29"})["date_to"], "2024-02-29")

    def test_only_public_cards(self):
        self.assertEqual(card_id(CARD + "/"), UID)
        self.assertEqual(card_url("/card/" + UID), CARD)
        self.assertEqual(client.card_target(UID), CARD)
        for bad in (
            "http" + CARD[5:],
            CARD + "?x=1",
            CARD + "#ref",
            CARD.replace("kad.arbitr.ru", "example.invalid"),
            CARD + "/extra",
        ):
            self.reject("invalid_card", card_id, bad)

    def test_pdf_urls_and_case_scope(self):
        self.assertEqual(pdf_url(ACT, CARD), ACT)
        stamp = ACT.replace("/Kad/PdfDocument/", "/Document/Pdf/") + "?isAddStamp=true"
        self.assertEqual(pdf_url(stamp), stamp)
        self.reject("invalid_document", pdf_url, ACT, OTHER)
        for bad in (
            ACT + "?x=1",
            ACT + "#extra",
            ACT.replace(ROOT, "https://example.invalid"),
            ACT.replace("Test", "../Test"),
            ACT.replace("Test", "X%2FY"),
            ACT.replace("Test", "X%252FY"),
            ACT.replace(".pdf", ".html"),
        ):
            self.reject("invalid_document", pdf_url, bad)

    def test_verification_and_limits_are_not_empty_results(self):
        for text, code in [
            ("Я не робот", "verification_required"),
            ("Подтвердите, что вы человек", "verification_required"),
            ("Слишком много запросов", "limited"),
            ("Ведутся технические работы", "site_unavailable"),
        ]:
            self.reject(code, check_view, text)
            self.reject(code, client.from_view, NUMBER + " " + text, CARD)

    def test_only_visible_identifiers_from_text(self):
        text = (
            NUMBER
            + " "
            + NUMBER
            + " 01.04.2024 09:30 "
            + CARD
            + " "
            + ACT
            + " https://example.invalid/file.pdf "
            + ACT.replace(UID, OTHER)
            + " Лишнее"
        )
        r = client.from_view(text, CARD)
        self.assertEqual(r["case_numbers"], [NUMBER])
        self.assertEqual(r["links"], [CARD, ACT])
        self.assertEqual(r["dates"], ["01.04.2024 09:30"])
        self.assertFalse(r["complete"])
        self.assertNotIn("Лишнее", str(r))
        self.reject("unconfirmed", client.from_view, "Пустой текст", ROOT)
        self.reject("invalid_card", client.from_view, NUMBER, "https://example.invalid")

    def test_visible_page_not_full_export(self):
        r = client.page_result({"rows": [ROW], "total": 5, "more": True}, FILTER)
        self.assertEqual((r["count"], r["next_page"], r["complete"]), (1, 2, False))
        self.assertEqual(r["cases"][0]["registration_date"], "01.04.2024")
        self.assertFalse(client.page_result({"rows": [ROW]}, FILTER)["complete"])
        self.assertTrue(client.page_result({"rows": [ROW], "total": 1}, FILTER)["complete"])

    def test_empty_requires_explicit_zero(self):
        for result in ({"rows": []}, {"rows": [], "total": 2}):
            self.reject("unconfirmed", client.page_result, result, FILTER)
        r = client.page_result({"rows": [], "total": 0}, FILTER)
        self.assertEqual(r["cases"], [])
        self.assertTrue(r["complete"])

    def test_no_duplicate_mismatched_or_silent_dropped_rows(self):
        for result, code in [
            ({"rows": [ROW, ROW]}, "duplicate"),
            ({"rows": [], "total": 0, "more": True}, "inconsistent"),
            (
                {
                    "rows": [
                        ROW,
                        ROW | {"href": card_url(OTHER), "label": NUMBER.replace("2024", "2023")},
                    ]
                },
                "mismatch",
            ),
            ({"rows": [ROW], "page": 2}, "page_unavailable"),
            ({"rows": [ROW], "total": 0}, "inconsistent"),
            ({"rows": [ROW | {"label": NUMBER.replace("2024", "2023")}]}, "mismatch"),
            ({"rows": [ROW | {"cells": ["одна колонка"]}]}, "schema_changed"),
            ({"rows": [ROW | {"href": "https://example.invalid"}]}, "schema_changed"),
        ]:
            self.reject(code, client.page_result, result, FILTER)

    def test_case_identity_and_partial_card(self):
        self.reject("mismatch", client.case_result, deepcopy(CASE), card_url(OTHER))
        self.reject(
            "mismatch",
            client.case_result,
            deepcopy(CASE),
            client.card_target(NUMBER.replace("2024", "2023")),
        )
        self.reject("unconfirmed", client.case_result, {"number": NUMBER, "source": CARD}, CARD)
        d = deepcopy(CASE)
        d["events"][1]["documents"] = [{"url": ACT.replace(UID, OTHER), "title": "Чужой акт"}]
        result = client.case_result(d, client.card_target(NUMBER))
        self.assertFalse(result["complete"])
        self.assertEqual([doc["url"] for doc in result["documents"]], [ACT])
        self.assertEqual(result["events"][1]["documents"], [])


class MockedClient(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.api = client.Client()
        self.browser = AsyncMock(side_effect=AssertionError("Вызов браузера запрещён"))
        self.enterContext(patch.object(client, "browser", self.browser))
        self.enterContext(patch.object(client.asyncio, "sleep", AsyncMock()))

    async def test_validation_and_local_calls_do_not_load_browser(self):
        status = await self.api.call("kad_status", {})
        self.assertTrue(status["read_only"])
        self.assertFalse(status["network_checked"])
        result = await self.api.call("kad_parse_view", {"text": NUMBER, "source": ROOT})
        self.assertEqual(result["mode"], "supplied_text")
        for name, params in [
            ("kad_search", {}),
            ("kad_get_case", {"case": "не номер"}),
            ("kad_read_document", {"url": "https://example.invalid/no.pdf"}),
            ("unknown", {}),
        ]:
            with self.assertRaises(KadError):
                await self.api.call(name, params)
        self.browser.assert_not_awaited()

    async def test_cached_card_and_visible_page_window(self):
        self.browser.side_effect = lambda _: deepcopy(CASE)
        query = {"case": UID, "limit": 1}
        first = await self.api.call("kad_list_events", query)
        second = await self.api.call("kad_list_events", query | {"offset": 1})
        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertEqual((first["observed"], first["count"], first["next_offset"]), (2, 1, 1))
        self.assertIsNone(second["next_offset"])
        self.assertEqual(second["events"][0]["date"], "03.04.2024")
        self.browser.assert_awaited_once()
        self.assertEqual(self.browser.await_args.args[0]["url"], CARD)

    async def test_missing_documents_not_reported_as_empty(self):
        self.browser.side_effect = lambda _: {"source": CARD, "number": NUMBER, "status": "Пример"}
        with self.assertRaises(KadError) as err:
            await self.api.call("kad_list_documents", {"case": UID})
        self.assertEqual(err.exception.code, "unconfirmed")

    async def test_refresh_replaces_cache(self):
        self.browser.side_effect = [deepcopy(CASE), deepcopy(CASE) | {"status": "Новый"}]
        await self.api.call("kad_get_case", {"case": UID})
        await self.api.call("kad_get_case", {"case": UID, "refresh": True})
        final = await self.api.call("kad_get_case", {"case": UID})
        self.assertTrue(final["cached"])
        self.assertEqual(final["status"], "Новый")
