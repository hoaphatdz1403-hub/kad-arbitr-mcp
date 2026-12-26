"""Read an official public KAD PDF, without browser identity, disk cache or login."""

import asyncio
from urllib.parse import urljoin, urlsplit

import httpx

from kad_types import KadError, pdf_url

_LIMIT = 25 * 1024**2
_REDIRECTS = {301, 302, 303, 307, 308}


def _verification():
    raise KadError(
        "verification_required",
        "КАД запросил проверку доступа вместо выдачи PDF. Откройте документ вручную.",
    )


def _redirect(source: str, location: str) -> str:
    if "captcha" in location.lower():
        _verification()
    if not location or len(location) > 1100 or any(ord(c) < 32 for c in location):
        raise KadError("invalid_redirect", "КАД вернул некорректный адрес для PDF.")
    try:
        target = pdf_url(urljoin(source, location))
    except (KadError, ValueError):
        raise KadError(
            "invalid_redirect", "Перенаправление за пределы публичных PDF КАД запрещено."
        ) from None
    # pdf_url validates the path before the two UUIDs are compared.
    if (
        target == source
        or urlsplit(source).path.lower().split("/")[3:5] != urlsplit(target).path.lower().split("/")[3:5]
    ):
        raise KadError(
            "invalid_redirect", "КАД перенаправил запрос на другой документ или ту же ссылку."
        )
    return target


async def _read(response: httpx.Response) -> bytes:
    mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    if response.status_code in (401, 403) or mime in ("text/html", "application/xhtml+xml"):
        _verification()
    if response.status_code == 429:
        raise KadError(
            "limited", "КАД ограничил частоту запросов. Остановите запросы и повторите позднее."
        )
    if response.status_code in (404, 410):
        raise KadError("document_unavailable", "Сервер не предоставил файл по указанной ссылке.")
    if response.status_code != 200:
        raise KadError(
            "site_unavailable", f"При получении PDF КАД ответил кодом HTTP {response.status_code}."
        )
    if response.headers.get("content-encoding", "identity").lower() not in ("identity", ""):
        raise KadError("invalid_pdf", "Сервер прислал неожиданно закодированный ответ.")
    size = response.headers.get("content-length")
    if size is not None and (not size.isdecimal() or len(size) > 16):
        raise KadError("invalid_pdf", "Не удалось проверить размер документа.")
    if size and int(size) > _LIMIT:
        raise KadError("document_too_large", "Размер PDF превышает 25 МиБ.")
    data = bytearray()
    async for chunk in response.aiter_raw(chunk_size=65536):
        if len(data) + len(chunk) > _LIMIT:
            raise KadError("document_too_large", "Размер PDF превышает 25 МиБ.")
        data.extend(chunk)
        if len(data) == len(chunk):
            head = data[:8192].lstrip(b" \t\r\n\xef\xbb\xbf").lower()
            if not head.startswith(b"%pdf-"):
                if any(
                    tag in head for tag in (b"captcha", b"<html", b"<!doctype", b"<script", b"<head")
                ):
                    _verification()
                raise KadError("invalid_pdf", "Ответ КАД не содержит заголовка PDF.")
    if not data or (size and int(size) != len(data)):
        raise KadError("invalid_pdf", "Получен пустой или неполный документ.")
    return bytes(data)


async def download(url: str) -> tuple[bytes, str]:
    """GET only, one validated same-case and same-document redirect at most."""
    current = pdf_url(url)
    try:
        async with (
            asyncio.timeout(25),
            httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                auth=None,
                timeout=httpx.Timeout(12, connect=7),
                headers={"Accept": "application/pdf", "Accept-Encoding": "identity"},
            ) as client,
        ):
            for hop in range(2):
                client.cookies.clear()
                async with client.stream("GET", current) as response:
                    if response.status_code not in _REDIRECTS:
                        return await _read(response), current
                    current = _redirect(current, response.headers.get("location", ""))
                    if hop:
                        raise KadError(
                            "invalid_redirect", "КАД вернул цепочку перенаправлений вместо PDF."
                        )
    except (httpx.TimeoutException, TimeoutError):
        raise KadError("timeout", "Превышено время загрузки PDF с КАД.") from None
    except (httpx.HTTPError, httpx.InvalidURL):
        raise KadError(
            "network_error", "Не удалось получить документ с КАД. Данные не подтверждены."
        ) from None
    raise KadError("invalid_redirect", "Не удалось определить конечный адрес PDF.")
