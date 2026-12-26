"""Public, read-only KAD inputs and outputs. No URL or cookie passthrough."""

import re
from datetime import date, datetime, timezone
from urllib.parse import urlsplit, unquote, quote
from typing import TypedDict

ROOT = "https://kad.arbitr.ru"
UUID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
CASE = r"[АA]\d{1,3}[А-Яа-яA-Za-z]?\s*[-–—]\s*\d{1,8}/(?:[12]\d{3}|\d{2})(?!\d)"
CARD = re.compile(rf"(?:https://kad\.arbitr\.ru)?/Card/({UUID})/?", re.I)
PDF = re.compile(
    rf"/(?:Kad/PdfDocument|Document/Pdf)/({UUID})/({UUID})/([a-zа-яё0-9][a-zа-яё0-9_()., -]{{1,225}}\.pdf)",
    re.I,
)


class KadError(Exception):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code


class CaseRow(TypedDict):
    case_number: str
    case_id: str
    card_url: str
    registration_date: str | None
    court_and_judge: str
    plaintiffs: str
    defendants: str


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean(s):
    return " ".join((s or "").replace("\u200b", "").split())


def normalize(s):
    if not isinstance(s, str) or not re.fullmatch(CASE, s.strip(), re.I):
        raise KadError("invalid_case", "Нужен номер арбитражного дела, например А40-76543/2024.")
    n = re.sub(r"\s+", "", s.strip()).translate(str.maketrans("A–—", "А--")).upper()
    n = "А" + n[1:]
    if len(n.split("/")[-1]) == 2:
        year = int(n[-2:])
        n = n[:-2] + str(year + (2000 if year <= date.today().year % 100 else 1900))
    return n


def card_id(value):
    if not isinstance(value, str):
        raise KadError("invalid_card", "Нужна ссылка КАД или UUID дела.")
    m = CARD.fullmatch(value.strip()) or re.fullmatch("(" + UUID + ")", value.strip(), re.I)
    if not m:
        raise KadError(
            "invalid_card",
            "Допускается только публичная ссылка https://kad.arbitr.ru/Card/<UUID> или UUID дела.",
        )
    return m[1].lower()


def card_url(value):
    return ROOT + "/Card/" + card_id(value)


def pdf_url(value, case=None):
    def reject():
        raise KadError(
            "invalid_document", "Нужна прямая ссылка на публичный судебный акт PDF с kad.arbitr.ru."
        )

    if not isinstance(value, str) or len(value) > 1100 or re.search(r"[\x00-\x1f\\#]", value):
        reject()
    try:
        u = urlsplit(value)
    except ValueError:
        reject()
    if (
        u.scheme != "https"
        or u.netloc.lower() != "kad.arbitr.ru"
        or u.query.lower() not in ("", "isaddstamp=true", "isaddstamp=false")
    ):
        reject()
    if re.search(r"%2f|%5c|%2e|%25", u.path, re.I):
        reject()
    path = unquote(u.path)
    m = PDF.fullmatch(path)
    if not m or ".." in path or (case and m[1].lower() != card_id(case)):
        reject()
    return ROOT + quote(path, safe="/_.-(),") + ("?" + u.query if u.query else "")


def search_args(args):
    out = {}
    if args.get("case_number") is not None:
        out["case_number"] = normalize(args["case_number"])
    if args.get("participant") is not None:
        s = clean(args["participant"])
        if (
            len(s) < 2
            or len(s) > 160
            or not re.search("[а-яёa-z0-9]", s, re.I)
            or re.search("[<>]|://", s)
        ):
            raise KadError("invalid_participant", "Укажите название, ИНН или ОГРН участника.")
        if s.isdigit() and len(s) not in (10, 12, 13, 15):
            raise KadError(
                "invalid_participant", "Числовой фильтр должен содержать 10, 12, 13 или 15 цифр."
            )
        out["participant"] = s
    if not out:
        raise KadError("missing_filter", "Нужен номер дела или участник. Запрос всей базы недоступен.")
    for name in ("date_from", "date_to"):
        if name in args:
            try:
                d = date.fromisoformat(args[name])
                if d.isoformat() != args[name]:
                    raise ValueError
            except (TypeError, ValueError):
                raise KadError("invalid_date", "Дата должна быть в формате ГГГГ-ММ-ДД.") from None
            out[name] = d.isoformat()
    if out.get("date_from", "") > out.get("date_to", "9999-12-31"):
        raise KadError("invalid_date", "Начало периода позже окончания.")
    out["page"] = args.get("page", 1)
    return out


def check_view(text):
    if re.search(
        r"капч[ауи]|подтвердите,? что вы|проверка на робота|введите (?:код|символы) с (?:картинки|изображения)|я не робот|captcha|проверку безопасности",
        text,
        re.I,
    ):
        raise KadError(
            "verification_required",
            "КАД запросил проверку в браузере. Не удалось прочитать сведения. Откройте официальный сайт вручную.",
        )
    if re.search(
        r"превышено (?:число|количество)|слишком много запросов|доступ ограничен|слишком часто",
        text,
        re.I,
    ):
        raise KadError("limited", "КАД ограничил доступ. Остановите запросы и повторите позднее.")
    if re.search(
        r"ведутся технические работы|сервис временно недоступен|произошла ошибка при", text, re.I
    ):
        raise KadError("site_unavailable", "КАД сообщил об ошибке или технических работах.")


def rows_from_links(rows):
    cases: list[CaseRow] = []
    seen = set()
    for row in rows:
        try:
            uid = card_id(row["href"])
        except KadError:
            continue
        m = re.search(CASE, clean(row["label"]), re.I)
        if not m:
            continue
        if uid in seen:
            raise KadError(
                "duplicate", "На странице обнаружена повторная карточка. Полнота выдачи не подтверждена."
            )
        seen.add(uid)
        cols = [clean(x) for x in row.get("cells", [])]
        if len(cols) < 4:
            raise KadError("schema_changed", "Не удалось сопоставить столбцы результатов КАД.")
        d = re.search(r"\b\d\d\.\d\d\.\d{4}\b", cols[0])
        cases.append(
            CaseRow(
                case_id=uid,
                case_number=normalize(m[0]),
                card_url=card_url(uid),
                registration_date=d[0] if d else None,
                court_and_judge=cols[1][:800],
                plaintiffs=cols[2][:1200],
                defendants=cols[3][:1200],
            )
        )
    return cases
