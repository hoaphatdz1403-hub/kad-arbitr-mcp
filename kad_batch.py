"""Background run for a single public case. Never import downloads or earlier case files."""

import asyncio
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kad_archive import _directory
from kad_batch_pdf import process_pdf
from kad_identity import annotate_identity
from kad_types import KadError, normalize, card_id, card_url, pdf_url, now

BASE = Path.home() / ".local/share/kad-arbitr-mcp"
ROOT = BASE / "runs"
HERE = Path(__file__).resolve().parent
MAX_RECORD = 36 * 1024 * 1024
FINAL = {"completed", "partial", "failed"}


def need(value, code="inconsistent"):
    if not value:
        raise KadError(code, "Проверка новой выгрузки КАД не пройдена.")


def uid(url):
    return url.split("/")[6].lower()


def catalogue(packet, number):
    """Only the newly visited chronology and headers can supply document URLs."""
    need(packet["type"] == "index" and normalize(packet["number"]) == number, "mismatch")
    card = card_url(packet["card"])
    need(packet["card"].lower().rstrip("/") == card.lower(), "invalid_card")
    docs, counts, pages = {}, {}, []

    def add(link, ref):
        url = pdf_url(link["url"], card)
        key = uid(url)
        if key not in docs:
            docs[key] = dict(
                index=len(docs) + 1, document_id=key, url=url, positions=[], status="pending"
            )
        docs[key]["positions"].append(
            dict(
                **ref,
                date=(link.get("date") or "")[:90],
                published=(link.get("published") or "")[:300],
                title=(link.get("title") or "")[:900],
            )
        )
        return key

    for page in packet["pages"]:
        i, j, n = page["instance"], page["page"], page["events"]
        need(all(type(v) is int and v > 0 for v in (i, j, n)))
        need(i in (len(counts), len(counts) + 1) and j == counts.get(i, 0) + 1, "page_gap")
        counts[i] = j
        found = set()
        for link in page["links"]:
            need(type(link["row"]) is int and 1 <= link["row"] <= n)
            found.add(add(link, dict(instance=i, page=j, row=link["row"])))
        pages.append(dict(instance=i, page=j, events=n, documents=len(found), links=len(page["links"])))
    need(pages and len(counts) == packet["instances"], "page_gap")
    for item in packet["headers"]:
        need(item["instance"] in counts)
        add(item, dict(instance=item["instance"], header=True))
    labels = packet.get("labels", [""] * len(counts))
    need(isinstance(labels, list) and len(labels) == len(counts)
         and all(isinstance(label, str) and len(label) <= 600 for label in labels))
    need(docs, "no_confirmed_documents")
    return dict(
        card_url=card,
        instances=len(counts),
        instance_labels=labels,
        chronology=pages,
        event_count=sum(x["events"] for x in pages),
        documents=list(docs.values()),
        documents_found=len(docs),
        references=sum(len(x["positions"]) for x in docs.values()),
    )


def persist(out, d):
    if d.get("audit") is not None:
        d["archive_access_attempts"] = d["audit"]["blocked_archive_access"]
    d.update(
        updated_at=now(),
        downloaded=sum("pdf" in x for x in d["documents"]),
        read=sum(bool(x.get("read_complete")) for x in d["documents"]),
        pdf_pages=sum(x.get("pages", 0) for x in d["documents"]),
        text_chars=sum(x.get("chars", 0) for x in d["documents"]),
        short_forms=[x["index"] for x in d["documents"] if x.get("short_form")],
    )
    temp = out / (".status-" + secrets.token_hex(8))
    with temp.open("x", encoding="utf8") as w:
        json.dump(d, w, ensure_ascii=False, indent=2)
    os.replace(temp, out / "manifest.json")


def record(out, number, doc, msg):
    need(
        doc["status"] == "pending" and msg["type"] == "pdf" and msg["index"] == doc["index"], "page_gap"
    )
    src = pdf_url(msg["source"])
    need(
        uid(src) == doc["document_id"]
        and card_id(src.split("/")[5]) == card_id(doc["url"].split("/")[5]),
        "origin_mismatch",
    )
    need(msg["http_status"] == 200 and msg.get("fresh") is True, "unconfirmed")
    raw = base64.b64decode(msg.pop("bytes"), validate=True)
    need(len(raw) == msg["size"] and hashlib.sha256(raw).hexdigest() == msg["sha256"], "invalid_pdf")
    doc.update(source=src, http_status=200, received_at=now(), fresh=True, network_bytes=len(raw))
    try:
        fields = process_pdf(raw, number, out, doc["index"])
        need(fields["sha256"] == msg["sha256"])
        doc.update(**fields, status="read" if fields["read_complete"] else "incomplete")
    except KadError as e:
        doc.update(status="rejected", code=e.code)


def read_message(f):
    line = f.readline(MAX_RECORD + 1)
    need(line and len(line) <= MAX_RECORD and line.endswith(b"\n"), "browser_error")
    packet = json.loads(line)
    if packet["type"] == "error":
        code = packet.get("code", "browser_error")
        need(isinstance(code, str) and re.fullmatch("[a-z_]{1,60}", code))
        info = {
            "limited": "КАД ограничил частоту запросов.",
            "verification_required": "КАД требует подтверждения доступа. Загрузка остановлена.",
            "unexpected_html": "КАД показал промежуточную страницу, переход к PDF не подтверждён.",
            "unconfirmed": "КАД не подтвердил загрузку страницы.",
            "mismatch": "Номер или адрес дела не совпал.",
        }
        error = KadError(code, info.get(code, "Новая выгрузка КАД прервана."))
        error.phase = packet.get("phase", "browser")
        error.pager = packet.get("pager")
        raise error
    return packet


def consume(out, d, f):
    first = read_message(f)
    for phase in ("search", "card", "chronology"):
        if first.get("type") != "progress":
            break
        need(first.get("phase") == phase)
        d["status"] = phase
        persist(out, d)
        first = read_message(f)
    d.update(catalogue(first, d["case_number"]), status="reading", provider=first["provider"])
    if first["provider"] == "webkit":
        # Save the live page boundaries and visible captions for offline audit.
        # The resume path below only uses the validated in-memory catalogue.
        evidence = json.dumps(first["pages"], ensure_ascii=False, indent=2).encode()
        with (out / "events.json").open("xb") as fp:
            fp.write(evidence)
        d.update(events_file="events.json", events_sha256=hashlib.sha256(evidence).hexdigest())
    persist(out, d)
    receive(out, d, f, d["documents"])


def receive(out, d, f, docs):
    for doc in docs:
        msg = read_message(f)
        if msg.get("type") == "unavailable":
            need(
                msg["index"] == doc["index"]
                and msg["code"]
                in {"invalid_pdf", "document_unavailable", "document_too_large", "network_error"}
            )
            doc.update(status="rejected", code=msg["code"])
        else:
            record(out, d["case_number"], doc, msg)
        doc["browser_session"] = d.get("browser_sessions", 1)
        persist(out, d)
    end = read_message(f)
    need(end["type"] == "end" and end["count"] == len(docs), "incomplete")


def resume_request(d, docs):
    """Only the pending subset of this live worker's freshly verified index."""
    card = card_url(d["card_url"])
    selected = []
    for doc in docs:
        idx = doc["index"]
        need(type(idx) is int and 0 < idx <= len(d["documents"]))
        need(d["documents"][idx - 1] is doc and doc["status"] == "pending", "page_gap")
        url = pdf_url(doc["url"], card)
        need(uid(url) == doc["document_id"], "origin_mismatch")
        need(not selected or selected[-1]["index"] < idx, "page_gap")
        selected.append(dict(index=idx, url=url))
    need(selected)
    return json.dumps(dict(card=card, documents=selected)).encode()


def consume_resume(out, d, f, docs):
    for phase in ("search", "card"):
        msg = read_message(f)
        need(msg.get("type") == "progress" and msg.get("phase") == phase, "unconfirmed")
    d["status"] = "reading"
    persist(out, d)
    receive(out, d, f, docs)


def browser_session(out, d, remaining, seconds):
    with tempfile.TemporaryDirectory(prefix="kad-fresh-") as tmp:
        command = [str(HERE / "kad-webkit"), d["case_number"]]
        payload = None
        if remaining is not None:
            payload = resume_request(d, remaining)
            command.append("--resume")
        env = {
            "HOME": str(Path.home()),
            "PATH": "/usr/bin:/bin:/usr/local/bin",
            "TMPDIR": tmp + "/",
            "LANG": "ru_RU.UTF-8",
        }
        proc = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.PIPE if payload else subprocess.DEVNULL,
            start_new_session=True,
            env=env,
            cwd=tmp,
        )

        def timeout(*_):
            raise KadError("timeout", "Браузер не подтвердил завершение операции.")

        signal.signal(signal.SIGALRM, timeout)
        signal.alarm(seconds)
        try:
            if payload is None:
                consume(out, d, proc.stdout)
            else:
                try:
                    with proc.stdin:
                        proc.stdin.write(payload)
                except BrokenPipeError:
                    # Prefer the explicit WebKit error (including access gates).
                    read_message(proc.stdout)
                    raise KadError("browser_error", "Не удалось передать список документов.") from None
                consume_resume(out, d, proc.stdout, remaining)
            need(proc.wait(timeout=15) == 0, "browser_error")
        finally:
            signal.alarm(0)
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()
            proc.stdout.close()


# Explicit allowlist. Access checks, rate limits, bad origins, protocol
# violations and invalid evidence never trigger another browser session.
TRANSIENT = {"network_error", "browser_error", "navigation_unconfirmed", "unexpected_html"}
MAX_SESSIONS = 16
BACKOFF = (5, 15, 35)


def run_browser(out, d):
    """Reconnect a failed browser, never load or merge an earlier run."""
    deadline = time.monotonic() + 7200
    stalled = 0
    d.update(browser_sessions=0, recoveries=[])
    while True:
        docs = d["documents"]
        remaining = [x for x in docs if x["status"] == "pending"] if docs else None
        need(remaining is None or remaining, "incomplete")
        before = d["downloaded"]
        d["browser_sessions"] += 1
        seconds = int(deadline - time.monotonic())
        need(seconds > 0, "timeout")
        try:
            browser_session(out, d, remaining, seconds)
        except KadError as exc:
            transient = exc.code in TRANSIENT
            if exc.code == "unconfirmed" and not d["documents"]:
                transient = getattr(exc, "phase", "") in ("chronology", "expand", "card", "search")
            if not transient or (d["documents"] and not any(
                doc["status"] == "pending" for doc in d["documents"]
            )):
                raise
            reason = exc.code
            if exc.code == "unexpected_html" and getattr(exc, "phase", "") != "download":
                raise
        else:
            # An unavailable response can be retried only for transient
            # transport failure. Preserve all confirmed pairs untouched.
            retry = [doc for doc in d["documents"] if doc.get("code") == "network_error"
                     and doc["status"] == "rejected" and doc.get("retries", 0) < 2]
            if not retry or d["browser_sessions"] >= MAX_SESSIONS:
                return
            for doc in retry:
                doc.update(status="pending", retries=doc.get("retries", 0) + 1)
                doc.pop("code")
            reason = "network_error"
        if before != d["downloaded"]:
            stalled = 0
        if stalled >= len(BACKOFF) or d["browser_sessions"] >= MAX_SESSIONS:
            raise KadError(reason, "Исчерпаны попытки автоматического продолжения загрузки.")
        delay = BACKOFF[stalled]
        need(time.monotonic() + delay < deadline, "timeout")
        pending = [doc["index"] for doc in d["documents"] if doc["status"] == "pending"]
        d["recoveries"].append(dict(at=now(), reason=reason, after_session=d["browser_sessions"],
                                    next_index=pending[0] if pending else None,
                                    remaining=len(pending), delay_seconds=delay))
        d["status"] = "recovering"
        persist(out, d)
        time.sleep(delay)
        stalled += 1


def enforce_fresh(out, audit):
    # Catch accidental imports of archived PDFs/TXT, Downloads or other runs in this worker.
    # This is a regression guard, not an OS security boundary.
    forbidden = [BASE / "pdf", Path.home() / "Downloads"]

    def guard(event, args):
        if (
            event not in {"open", "os.listdir", "os.scandir"}
            or not args
            or not isinstance(args[0], (str, bytes))
        ):
            return
        path = Path(os.path.abspath(os.fsdecode(args[0])))
        if any(path.is_relative_to(base) for base in forbidden) or (
            path.is_relative_to(ROOT) and path != ROOT and not path.is_relative_to(out)
        ):
            audit["blocked_archive_access"] += 1
            raise PermissionError("No archive access in a fresh run")
        if event == "open" and path.suffix.lower() in {".pdf", ".txt"} and not path.is_relative_to(out):
            audit["blocked_archive_access"] += 1
            raise PermissionError("Only fresh response bytes are accepted")

    sys.addaudithook(guard)


def worker(out, number, audit=None):
    os.umask(0o077)
    os.close(_directory(out))
    need({p.name for p in out.iterdir()} == {".active"}, "archive_conflict")
    d = dict(
        run_id=out.name,
        case_number=normalize(number),
        started_at=now(),
        status="searching",
        complete=False,
        documents=[],
        connector_version='1.3.0',
        documents_found=0,
        audit=audit if audit is not None else {"blocked_archive_access": 0},
        input_policy="fresh_browser_only",
        empty_at_start=True,
        scope="Публичные ссылки на PDF в доступных инстанциях КАД. ЭП не проверялись. Без OCR.",
    )
    persist(out, d)
    try:
        run_browser(out, d)
        d["status"] = "checking"
        persist(out, d)
        d["identity"] = annotate_identity(out, d["documents"])
        need(not audit or not audit["blocked_archive_access"], "archive_conflict")
        d["complete"] = bool(
            d["documents_found"] and d["read"] == d["documents_found"] and d["downloaded"] == d["read"]
        )
        d["status"] = "completed" if d["complete"] else "partial"
    except Exception as e:
        d.update(
            phase=getattr(e, "phase", d.get("status")),
            pager=getattr(e, "pager", None),
            status="partial" if d["downloaded"] else "failed",
            code=e.code if isinstance(e, KadError) else "browser_error",
            message=str(e) if isinstance(e, KadError) else "Сбой при проверке браузера или данных КАД.",
        )
    d["finished_at"] = now()
    persist(out, d)


def load_bytes(path, size):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
        st = os.fstat(file.fileno())
        need(
            stat.S_ISREG(st.st_mode)
            and st.st_uid == os.getuid()
            and st.st_nlink == 1
            and st.st_size <= size,
            "invalid_local_copy",
        )
        return file.read(size + 1)


def status(key, doc_index=None, offset=0, limit=20):
    need(isinstance(key, str) and re.fullmatch("[0-9a-f]{32}", key), "invalid_arguments")
    folder = ROOT / key
    need(folder.is_dir() and not folder.is_symlink() and not ROOT.is_symlink(), "unknown_run")
    try:
        data = json.loads(load_bytes(folder / "manifest.json", 64 * 1024**2))
    except (ValueError, OSError):
        raise KadError("unknown_run", "Сводка запуска недоступна.") from None
    need(data["run_id"] == key)
    docs = data.pop("documents")
    if doc_index is not None:
        need(type(doc_index) is int and 1 <= doc_index <= len(docs), "invalid_arguments")
        item = docs[doc_index - 1]
        if "identity" not in data:
            item.update(identity="unknown", review_required=True, exclude_from_findings=True)
        need(
            item.get("txt") == f"Тексты/{doc_index:04d}.txt" and not (folder / "Тексты").is_symlink(),
            "document_unavailable",
        )
        raw = load_bytes(folder / item["txt"], 128 * 1024**2)
        need(hashlib.sha256(raw).hexdigest() == item["txt_sha256"], "invalid_local_copy")
        txt = raw.decode()
        need(0 <= offset <= len(txt), "invalid_arguments")
        return dict(
            run_id=key,
            case_number=data["case_number"],
            document=item,
            text=txt[offset : offset + 30000],
            next_offset=offset + 30000 if offset + 30000 < len(txt) else None,
            complete=data["complete"],
        )
    need(0 <= offset <= len(docs) and 1 <= limit <= 30, "invalid_arguments")
    if data["status"] not in FINAL:
        handle = os.open(folder / ".active", os.O_RDONLY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                data.update(status="interrupted", complete=False, code="worker_stopped")
        finally:
            os.close(handle)
    return dict(
        **data,
        folder=str(folder),
        manifest=str(folder / "manifest.json"),
        documents=[
            {k: v for k, v in r.items() if k != "positions"} for r in docs[offset : offset + limit]
        ],
        next_offset=offset + limit if offset + limit < len(docs) else None,
    )


async def start(number, wait_seconds=80):
    number = normalize(number)
    need(type(wait_seconds) is int and 0 <= wait_seconds <= 90, "invalid_arguments")
    os.close(_directory(ROOT))
    with os.fdopen(
        os.open(ROOT / ".batch-lock", os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600),
        "wb",
    ) as lock:
        st = os.fstat(lock.fileno())
        need(
            stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1, "unsafe_archive"
        )
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise KadError("busy", "Уже выполняется выгрузка КАД. Дождитесь её завершения.") from None
        key = secrets.token_hex(16)
        folder = ROOT / key
        folder.mkdir(mode=0o700)
        child = subprocess.Popen(
            [sys.executable, "-IB", str(Path(__file__).resolve()), key, number, str(lock.fileno())],
            cwd=folder,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            pass_fds=(lock.fileno(),),
        )
    started = time.monotonic()
    while True:
        ended = child.poll() is not None
        if (folder / "manifest.json").exists():
            d = status(key, limit=1)
            if ended or d["status"] in FINAL or time.monotonic() - started >= wait_seconds:
                d.pop("documents")
                d.pop("next_offset")
                return d
        if ended or time.monotonic() - started > wait_seconds + 6:
            raise KadError("worker_stopped", "Процесс выгрузки не вернул сводку. Код запуска " + key)
        await asyncio.sleep(0.4)


if __name__ == "__main__":
    token, number, fd = sys.argv[1:]
    need(re.fullmatch("[0-9a-f]{32}", token) and Path.cwd() == ROOT / token)
    os.umask(0o077)
    with (Path.cwd() / ".active").open("x") as active:
        fcntl.flock(active, fcntl.LOCK_EX)
        audit = {"blocked_archive_access": 0}
        enforce_fresh(Path.cwd(), audit)
        worker(Path.cwd(), number, audit)
