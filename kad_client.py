"""Typed client for interactive public lookups. Never loads an existing user profile."""

from __future__ import annotations

import asyncio
import os
import json
import re
import signal
from pathlib import Path
from urllib.parse import quote
from tempfile import TemporaryDirectory
from time import monotonic
from copy import deepcopy

from kad_view import card_view, search_view, tag
from kad_pdf import extract_pdf, saved_pdf
from kad_types import (
    ROOT,
    CASE,
    KadError,
    now,
    clean,
    normalize,
    card_id,
    card_url,
    pdf_url,
    search_args,
    rows_from_links,
    check_view,
)

BASE = Path.home() / ".local/share/kad-arbitr-mcp"
ENGINE = BASE / "runtime/Electron.app/Contents/MacOS/Electron"
SCRIPT = Path(__file__).with_name("browser.cjs").resolve()
NUMBER_URL = ROOT + "/Card?number="


def card_target(s):
    if re.fullmatch(CASE, s.strip(), re.I):
        return NUMBER_URL + quote(normalize(s))
    return card_url(s)


async def browser(args):
    if not ENGINE.exists():
        raise KadError("browser_unavailable", "Не найден браузерный компонент коннектора.")
    with TemporaryDirectory(prefix="kad-session-") as tmp:
        env = {
            "KAD_TEMP": tmp,
            "TMPDIR": tmp + "/",
            "HOME": str(Path.home()),
            "PATH": "/usr/bin:/bin",
            "LANG": "ru_RU.UTF-8",
        }
        proc = await asyncio.create_subprocess_exec(
            str(ENGINE),
            str(SCRIPT),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            cwd=tmp,
            start_new_session=True,
        )
        try:
            async with asyncio.timeout(94):
                data, _ = await proc.communicate(json.dumps(args, ensure_ascii=False).encode())
        finally:
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()
        try:
            if len(data) > 36 * 1024 * 1024:
                raise ValueError
            reply = json.loads(data)
        except (ValueError, UnicodeError):
            raise KadError(
                "browser_error", "Браузер не вернул читаемый ответ. Данные не подтверждены."
            ) from None
        if reply.get("ok") is not True:
            raise KadError(
                reply.get("code", "unconfirmed"), reply.get("message", "Ответ КАД не подтверждён.")
            )
        return reply


def page_result(result, q):
    rows = rows_from_links(result["rows"])
    if len(rows) != len(result["rows"]):
        raise KadError("schema_changed", "Не все строки распознаны.")
    total = result.get("total")
    page = result.get("page", 1)
    if page != q["page"]:
        raise KadError("page_unavailable", "КАД вернул другую страницу.")
    if total is not None and total < len(rows):
        raise KadError("inconsistent", "На странице больше строк, чем объявлено.")
    if not rows and result.get("more"):
        raise KadError("inconsistent", "КАД показывает пустой список со следующей страницей.")
    if not rows and total != 0:
        raise KadError("unconfirmed", "Нет подтверждения пустой выдачи в КАД.")
    if q.get("case_number") and rows and not all(r["case_number"] == q["case_number"] for r in rows):
        raise KadError("mismatch", "Не все номера соответствуют запросу. Проверьте запрос вручную.")
    return dict(
        source=ROOT + "/",
        filters=q,
        page=page,
        count=len(rows),
        total=total,
        next_page=page + 1 if result.get("more") else None,
        complete=(page == 1 and total == len(rows) and not result.get("more")),
        cases=rows,
        scope="Видимые поля одной страницы КАД. Список участников в строке может быть сокращён.",
    )


def case_result(d, query):
    d = deepcopy(d)
    num = normalize(d.get("number", ""))
    if query.startswith(NUMBER_URL):
        if NUMBER_URL + quote(num) != query:
            raise KadError("mismatch", "Номер открытой карточки не совпал с запросом.")
        source = query if d["source"] == query else card_url(d["source"])
    else:
        source = card_url(d["source"])
        if source != query:
            raise KadError("mismatch", "КАД открыл другую карточку.")
    uid = None if source.startswith(NUMBER_URL) else card_id(source)
    if not d.get("instances") and not d.get("status"):
        raise KadError("unconfirmed", "Карточка загружена не полностью.")
    docs = {}
    for row in d.get("events", []) + d.get("instances", []):
        kept = []
        for item in row.get("documents", []):
            try:
                url = pdf_url(item["url"], uid)
            except KadError:
                continue
            if url not in docs:
                docs[url] = {
                    **item,
                    "url": url,
                    "date": row.get("date") or None,
                    "published": row.get("published") or None,
                }
            kept.append({"url": url, "title": item["title"]})
        row["documents"] = kept
    return dict(
        source=source,
        case_number=num,
        case_id=uid,
        status=d.get("status"),
        participants=d.get("parties", {}),
        instances=d.get("instances", []),
        events=d.get("events", []),
        documents=list(docs.values()),
        complete=False,
        scope="Только видимые данные карточки КАД. Участники и хронология могут быть сокращены. Полнота не установлена.",
    )


def from_view(text, source):
    """Parse a plain visible excerpt without opening it or claiming an independent check."""
    check_view(text)
    location = card_url(source) if source not in {ROOT, ROOT + "/"} else ROOT + "/"
    nums = []
    for match in re.finditer(CASE, text, re.I):
        number = normalize(match[0])
        if number not in nums:
            nums.append(number)
    if not nums:
        raise KadError("unconfirmed", "В видимом тексте нет номера дела.")
    refs = []
    for link in re.findall(r'https://kad\.arbitr\.ru/[^\s<>"\]]+', text, re.I):
        try:
            url = card_url(link.rstrip(").,"))
        except KadError:
            try:
                url = pdf_url(link.rstrip(").,"), location if location != ROOT + "/" else None)
            except KadError:
                continue
        if url not in refs:
            refs.append(url)
    dates = list(dict.fromkeys(re.findall(r"\b\d\d\.\d\d\.\d{4}(?: \d\d:\d\d(?::\d\d)?)?", text)))
    return dict(
        source=location,
        case_numbers=nums[:50],
        dates=dates[:100],
        links=refs[:50],
        count=len(nums),
        complete=False,
        scope="Введённый фрагмент. Даты извлечены без установления их процессуального значения. Повторного запроса в КАД не было.",
    )


class Client:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.last = 0.0
        self.cache = {}

    async def fetch(self, params, ttl=0, refresh=False):
        key = json.dumps(params, sort_keys=True)
        async with self.lock:
            if refresh:
                for k in list(self.cache):
                    if json.loads(k).get("url") == params.get("url"):
                        self.cache.pop(k)
            if ttl and key in self.cache and monotonic() - self.cache[key][0] < ttl:
                return self.cache[key][1], True
            await asyncio.sleep(max(0, self.last + 1 - monotonic()))
            try:
                d = await browser(params)
                d["retrieved_at"] = now()
                if ttl:
                    self.cache = {k: v for k, v in self.cache.items() if monotonic() - v[0] < 90}
                    if len(self.cache) >= 4:
                        self.cache.pop(next(iter(self.cache)))
                    self.cache[key] = (monotonic(), d)
                return d, False
            finally:
                self.last = monotonic()

    async def case_act(self, a):
        """Single isolated browser run or the downloaded artifact of the active Codex Chrome session."""
        import base64
        from kad_chrome import receive, read_verified, identity

        number = normalize(a["case_number"])
        index = a.get("act_index", 1)
        page = a.get("page", 1)
        for value, bound in ((index, 50), (page, 1000)):
            if type(value) is not int or not 1 <= value <= bound:
                raise KadError("invalid_arguments", "Неверный порядковый номер или страница.")
        if "chrome" in a:
            c = a["chrome"]
            card = card_url(c["card"])
            link = pdf_url(c["url"], card)
            if index > c["act_count"]:
                raise KadError("act_unavailable", "Позиция акта выходит за видимую страницу.")
            async with self.lock:
                for attempt in range(4):
                    try:
                        data, source = await asyncio.to_thread(receive, link, number)
                        break
                    except KadError as e:
                        if attempt == 3 or e.code not in ("download_pending", "unverified_origin"):
                            raise
                        await asyncio.sleep(1)
            provider = "chrome"
            observed = c["act_count"]
            event_date = c.get("date")
            retrieved = now()
        else:
            d, _ = await self.fetch(
                {"mode": "case_act", "case_number": number, "page": page, "act_index": index}
            )
            if normalize(d["number"]) != number:
                raise KadError("mismatch", "Открылось другое дело.")
            card = card_url(d["card"])
            link = pdf_url(d["document"], card)
            source = pdf_url(d["source"], card)
            observed = d["act_count"]
            if index > observed or identity(link) != identity(source):
                raise KadError("origin_mismatch", "Документ не совпал с исходной ссылкой.")
            data = base64.b64decode(d["bytes"], validate=True)
            provider = "electron"
            event_date = d["event_date"]
            retrieved = d["retrieved_at"]
        report = await asyncio.to_thread(read_verified, data, number, BASE / "pdf", a)
        return dict(
            mode="browser",
            provider=provider,
            case_number=number,
            case_id=card_id(card),
            card_url=card,
            document_url=link,
            source=source,
            retrieved_at=retrieved,
            act_count=observed,
            act_index=index,
            chronology_page=page,
            event_date=event_date,
            complete=False,
            scope="Один PDF. Проверьте next_page и truncated. Номер подтверждён текстом, электронная подпись не проверялась. Позиция, число актов и дата события относятся к видимой хронологии.",
            **report,
        )

    async def call(self, tool, a):
        if tool == "kad_case_all":
            from kad_batch import start

            return await start(a["case_number"], a.get("wait_seconds", 80))
        if tool == "kad_batch_status":
            from kad_batch import status

            return await asyncio.to_thread(
                status, a["run_id"], a.get("document_index"), a.get("offset", 0), a.get("limit", 20)
            )
        if tool == "kad_case_act":
            return await self.case_act(a)
        if tool == "kad_status":
            return dict(
                read_only=True,
                version="1.2.0",
                remote_read_only=True,
                local_effect="kad_case_act сохраняет один PDF, kad_case_all создаёт новый каталог для PDF, текстов и журнала проверки.",
                source=ROOT + "/",
                engine_installed=ENGINE.is_file(),
                batch_engine_installed=os.access(Path(__file__).with_name("kad-webkit"), os.X_OK),
                network_checked=False,
                scope="Локальная проверка подключения. Для проверки сайта вызовите kad_courts.",
            )
        if tool == "kad_parse_view":
            return dict(mode="supplied_text", **from_view(a["text"], a["source"]))
        if tool == "kad_courts":
            d, hit = await self.fetch({"mode": "courts"}, 90)
            courts = d["courts"]
            if not courts:
                raise KadError("unconfirmed", "КАД не показал справочник.")
            q = clean(a.get("query", "")).lower().replace("ё", "е")
            found = [r for r in courts if q in (r["code"] + " " + r["name"]).lower().replace("ё", "е")]
            return dict(
                source=ROOT + "/",
                cached=hit,
                retrieved_at=d["retrieved_at"],
                total=len(courts),
                count=len(found),
                courts=found,
            )
        if tool == "kad_search":
            q = search_args(a)
            if "browser_view" in a:
                v = a["browser_view"]
                return tag(page_result(search_view(v, q), q), v)
            d, _ = await self.fetch({"mode": "search", "filters": q})
            return tag(dict(retrieved_at=d["retrieved_at"], **page_result(d, q)), None)
        if tool == "kad_read_document":
            url = pdf_url(a["url"])
            if "saved_sha256" in a:
                try:
                    data = await asyncio.to_thread(saved_pdf, BASE / "pdf", a["saved_sha256"])
                except ValueError as e:
                    raise KadError("invalid_local_copy", str(e)) from None
                meta = dict(
                    mode="local_copy",
                    source=url,
                    parsed_at=now(),
                    source_verified=False,
                    scope="Локальный экземпляр. Хеш файла проверен. Принадлежность этой ссылки документу и подлинность акта сервером не подтверждены.",
                )
            else:
                from kad_download import download

                async with self.lock:
                    await asyncio.sleep(max(0, self.last + 1 - monotonic()))
                    try:
                        data, source = await download(url)
                    finally:
                        self.last = monotonic()
                meta = dict(mode="direct", source=pdf_url(source), retrieved_at=now())
            try:
                report = await asyncio.to_thread(
                    extract_pdf,
                    data,
                    a.get("first_page", 1),
                    a.get("max_pages", 3),
                    a.get("max_chars", 12000),
                )
            except ValueError as e:
                raise KadError("invalid_pdf", str(e)) from None
            return dict(**meta, **report)
        if tool not in ("kad_get_case", "kad_list_events", "kad_list_documents"):
            raise KadError("invalid_arguments", "Неизвестная операция.")
        url = card_target(a["case"])
        v = a.get("browser_view")
        page = a.get("page", 1)
        if v is not None:
            if a.get("refresh"):
                raise KadError("invalid_arguments", "refresh используется только при прямом запросе.")
            d, hit = card_view(v, page), False
        else:
            d, hit = await self.fetch(
                {"mode": "card", "url": url, "expand": tool != "kad_get_case", "page": page},
                60,
                a.get("refresh", False),
            )
        r = case_result(d, url)
        events = r.pop("events")
        docs = r.pop("documents")
        if tool != "kad_get_case":
            r.pop("participants")
            r.pop("instances")
            if d.get("page", 1) != page:
                raise KadError("page_unavailable", "Не подтверждён номер страницы хронологии.")
            last = d.get("last_page")
            r.update(page=page, last_page=last, next_page=page + 1 if last and page < last else None)
            kind = "events" if tool == "kad_list_events" else "documents"
            rows = events if kind == "events" else docs
            if not rows:
                raise KadError(
                    "unconfirmed",
                    "КАД не показал запрошенные строки. Это не подтверждает их отсутствие.",
                )
            start = a.get("offset", 0)
            end = start + a.get("limit", 10)
            r.update(
                {kind: rows[start:end]},
                observed=len(rows),
                count=len(rows[start:end]),
                offset=start,
                next_offset=end if end < len(rows) else None,
            )
        if not v:
            r.update(cached=hit, retrieved_at=d["retrieved_at"])
        return tag(r, v)
