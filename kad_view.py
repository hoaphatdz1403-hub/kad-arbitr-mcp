"""Optional input from the visible KAD page read by the host. Never opens URLs."""

import json
import re
from datetime import datetime
from kad_types import ROOT, KadError, card_url, normalize, pdf_url, clean, check_view, now


def _field(n=400):
    return {"type": "string", "maxLength": n, "minLength": 1}


def _rows(help_text, maximum):
    return {
        "type": "array",
        "maxItems": 50,
        "minItems": 1,
        "description": help_text,
        "items": {
            "type": "array",
            "minItems": 2,
            "maxItems": maximum,
            "items": {"type": "string", "maxLength": 1200},
        },
    }


_page = {"type": "integer", "minimum": 1, "maximum": 1000}
_SEARCH = "Строки с видимой страницы КАД. Массивы [номер, ссылка Card, дата ДД.ММ.ГГГГ, суд, истцы, ответчики]. Можно опускать последние столбцы."
_EVENTS = "Видимая хронология. Массивы [дата ДД.ММ.ГГГГ, вид события, ссылка PDF, публикация, заголовок]. Для пропусков используйте пустые строки. Последние поля можно опускать."
_EXPLANATION = "Резервный ввод. Если открыт КАД в браузере Codex, передайте только видимые поля этой страницы. Сетевого запроса и независимой сверки сервером не будет."
SEARCH_VIEW = {
    "type": "object",
    "additionalProperties": False,
    "description": _EXPLANATION,
    "required": ["source", "page", "rows"],
    "properties": {
        "source": {"type": "string", "enum": [ROOT + "/"]},
        "page": _page,
        "rows": _rows(_SEARCH, 6),
        "total": {"type": "integer", "minimum": 1, "maximum": 100000000},
        "more": {"type": "boolean"},
    },
}
CARD_VIEW = {
    "type": "object",
    "additionalProperties": False,
    "description": _EXPLANATION,
    "required": ["source", "number", "status"],
    "properties": {
        "source": {
            **_field(160),
            "description": "Ссылка https://kad.arbitr.ru/Card/<UUID> открытой карточки.",
        },
        "number": _field(40),
        "status": _field(400),
        "instance": _field(650),
        "page": _page,
        "last_page": _page,
        "rows": _rows(_EVENTS, 5),
        "participants": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                k: {"type": "array", "maxItems": 40, "items": _field(300)}
                for k in ("plaintiffs", "defendants", "third", "others")
            },
        },
    },
}


def _check(view):
    text = json.dumps(view, ensure_ascii=False)
    if len(text) > 65000 or re.search(r"<[a-z/]|(?:cookie|authorization|bearer)\s*[:= ]", text, re.I):
        raise KadError(
            "invalid_view",
            "Передавайте только видимые поля КАД, без кода, заголовков или учётных данных.",
        )
    check_view(text)


def _date(value):
    if value:
        try:
            if datetime.strptime(value, "%d.%m.%Y").strftime("%d.%m.%Y") == value:
                return value
        except ValueError:
            pass
        raise KadError("invalid_date", "Дата в строке должна иметь вид ДД.ММ.ГГГГ.")
    return ""


def search_view(view, filters):
    _check(view)
    rows = []
    for row in view["rows"]:
        num, src, date, court, left, right = map(clean, row + [""] * (6 - len(row)))
        num = normalize(num)
        if date:
            d = "-".join(_date(date).split(".")[::-1])
            if not filters.get("date_from", "") <= d <= filters.get("date_to", "9999-12-31"):
                raise KadError("mismatch", "Дата регистрации вне периода запроса.")
        rows.append(dict(href=card_url(src), label=num, cells=[date + " " + num, court, left, right]))
    return dict(rows=rows, total=view.get("total"), more=view.get("more"), page=view["page"])


def card_view(view, requested_page):
    _check(view)
    source = card_url(view["source"])
    page = view.get("page", 1)
    last = view.get("last_page")
    if page != requested_page or last is not None and last < page:
        raise KadError("page_unavailable", "Номер страницы хронологии не соответствует запросу.")
    if not clean(view["status"]):
        raise KadError("unconfirmed", "Нет статуса из заголовка карточки.")
    events = []
    for row in view.get("rows", []):
        date, kind, url, published, title = map(clean, row + [""] * (5 - len(row)))
        if not kind:
            raise KadError("invalid_view", "Не указан вид события.")
        links = [{"url": pdf_url(url, source), "title": title or kind}] if url else []
        events.append(
            {
                "date": _date(date),
                "kind": kind,
                "published": published,
                "result": title,
                "documents": links,
            }
        )
    return dict(
        source=source,
        number=normalize(view["number"]),
        status=clean(view["status"]),
        parties=view.get("participants", {}),
        page=page,
        last_page=last,
        instances=[{"summary": clean(view["instance"])}] if view.get("instance") else [],
        events=events,
    )


def tag(result, view):
    if view is None:
        result["mode"] = "direct"
    else:
        result.update(
            mode="browser_view",
            parsed_at=now(),
            complete=False,
            scope="Только переданные видимые строки из браузера. Сервер не запрашивал КАД повторно. Полнота и соответствие фильтрам требуют сверки с сайтом.",
        )
    return result
