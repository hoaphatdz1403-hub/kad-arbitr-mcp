"""In-memory HTTP transport only. No court traffic in the tests."""

import unittest
from unittest.mock import patch

import httpx
from kad_download import download
from kad_types import KadError

_URL = "https://kad.arbitr.ru/Kad/PdfDocument/11111111-1111-1111-1111-111111111111/22222222-2222-2222-2222-222222222222/test.pdf"
_TARGET = _URL.replace("/Kad/PdfDocument/", "/Document/Pdf/")
_DATA = b"%PDF-1.7\nsample\n%%EOF"


class DownloadTests(unittest.IsolatedAsyncioTestCase):
    async def run_fake(self, *replies):
        calls = []

        def handler(request):
            self.assertEqual(request.method, "GET")
            self.assertNotIn("cookie", request.headers)
            self.assertNotIn("authorization", request.headers)
            calls.append(str(request.url))
            return replies[len(calls) - 1]

        client = httpx.AsyncClient

        def fake(**kw):
            self.assertFalse(kw["trust_env"])
            self.assertFalse(kw["follow_redirects"])
            return client(transport=httpx.MockTransport(handler), **kw)

        with patch("kad_download.httpx.AsyncClient", side_effect=fake):
            result = await download(_URL)
        self.assertEqual(len(calls), len(replies))
        return result

    async def test_allowed(self):
        r = await self.run_fake(
            httpx.Response(302, headers={"Location": _TARGET, "Set-Cookie": "demo=ignore; Path=/"}),
            httpx.Response(200, stream=httpx.ByteStream(_DATA)),
        )
        self.assertEqual(r, (_DATA, _TARGET))

    async def test_redirects(self):
        for target in (
            _TARGET.replace("22222222", "11111111"),
            _TARGET.replace("11111111", "22222222"),
            _TARGET.replace("kad.arbitr.ru", "example.org"),
            _URL,
        ):
            with self.assertRaises(KadError) as err:
                await self.run_fake(httpx.Response(302, headers={"Location": target}))
            self.assertEqual(err.exception.code, "invalid_redirect")
        with self.assertRaises(KadError) as err:
            await self.run_fake(
                httpx.Response(302, headers={"Location": _TARGET}),
                httpx.Response(302, headers={"Location": _URL}),
            )
        self.assertEqual(err.exception.code, "invalid_redirect")

    async def test_verification(self):
        for response in (
            httpx.Response(302, headers={"Location": "/PravoCaptcha"}),
            httpx.Response(200, headers={"Content-Type": "text/html"}),
            httpx.Response(200, stream=httpx.ByteStream(b"  <!DOCTYPE html>")),
            httpx.Response(403),
        ):
            with self.assertRaises(KadError) as err:
                await self.run_fake(response)
            self.assertEqual(err.exception.code, "verification_required")

    async def test_limit(self):
        with self.assertRaises(KadError) as err:
            await self.run_fake(httpx.Response(200, headers={"Content-Length": "30000000"}))
        self.assertEqual(err.exception.code, "document_too_large")
        with patch("kad_download._LIMIT", 10), self.assertRaises(KadError) as err:
            await self.run_fake(httpx.Response(200, stream=httpx.ByteStream(_DATA)))
        self.assertEqual(err.exception.code, "document_too_large")
