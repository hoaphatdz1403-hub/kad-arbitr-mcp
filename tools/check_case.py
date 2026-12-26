"""Один вызов kad_case_act через Codex, затем локальная перепроверка оригинала.

~/.local/share/kad-arbitr-mcp/venv/bin/python -B tools/check_case.py CASE_NUMBER [--case-id UUID] [--act-index 1]
"""

import argparse
import asyncio
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parent))
STORE = Path.home() / ".local/share/kad-arbitr-mcp/pdf"
LIMIT = 25 * 1024 * 1024
PAGES = 3


def read_original(digest):
    if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("missing_digest")
    folder = os.open(STORE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        fd = os.open(digest + ".pdf", flags, dir_fd=folder)
        with os.fdopen(fd, "rb") as fp:
            entry = os.fstat(fd)
            if not (
                stat.S_ISREG(entry.st_mode)
                and entry.st_nlink == 1
                and entry.st_uid == os.getuid()
                and 0 < entry.st_size <= LIMIT
            ):
                raise ValueError("invalid_file")
            data = fp.read(LIMIT + 1)
    finally:
        os.close(folder)
    if len(data) != entry.st_size or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("hash_mismatch")
    return data


def inspect_pdf(data, number, allow_short):
    """Отдельный разбор исходных байтов без вызова парсера MCP."""
    import pypdf

    pypdf.overwrite_configuration(
        page_tree_maximum_entries=10000,
        zlib_maximum_output_length=16 * 1024**2,
        stream_decoding_work_maximum_length=48 * 1024**2,
        stream_parsing_work_maximum_count=500000,
    )
    reader = pypdf.PdfReader(io.BytesIO(data), strict=False)
    if reader.is_encrypted:
        raise ValueError("encrypted")
    total = len(reader.pages)
    docket, year = number.split("/")

    # Generate the independent pattern only from validated, escaped identifiers.
    def spaced(value):
        return r"\s*".join(map(re.escape, value))

    years = spaced(year)
    if allow_short:
        years += "|" + spaced(year[-2:]) + r"(?!\s+\d\s*\d(?!\d))"
    pattern = re.compile(
        r"(?<!\w)[АA]\s*" + spaced(docket[1:] + "/") + r"\s*(?:" + years + r")(?!\w)", re.I
    )
    found = []
    for i in range(min(total, PAGES)):
        text = unicodedata.normalize("NFKC", reader.pages[i].extract_text() or "")
        text = re.sub(r"[\x00\u00ad\u200b\ufeff]+", "", text)
        if pattern.search(re.sub(r"[‐‑‒–—−]", "-", text)):
            found.append(i + 1)
    return {"total_pages": total, "matching_pages": found}


def inspect_isolated(data, number):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from kad_types import normalize

    number = normalize(number)
    short = normalize(number[:-4] + number[-2:]) == number
    script = str(Path(__file__).resolve())
    cmd = [sys.executable, "-IB", script, "--inspect-stdin", number, str(int(short))]
    if sys.platform == "darwin":
        policy = """(version 1)(allow default)(deny network*)(deny file-write*)(deny process-fork)
        (deny file-read-data (subpath "/Users") (subpath "/Volumes"))
        (allow file-read-data (subpath (param "venv")) (subpath (param "python"))
            (literal (param "script")))"""
        cmd = [
            "/usr/bin/sandbox-exec",
            "-D",
            "venv=" + sys.prefix,
            "-D",
            "python=" + sys.base_prefix,
            "-D",
            "script=" + script,
            "-p",
            policy,
            *cmd,
        ]
    result = subprocess.run(
        cmd,
        cwd="/",
        input=data,
        env={"LC_ALL": "en_US.UTF-8"},
        timeout=15,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    return json.loads(result.stdout)


def verify(result, index, number, expected_id):
    call = result.get("call") or {}
    report = {"ok": False, "tool": "kad_case_act", "act_index": index}
    if not result.get("ok") or call.get("isError"):
        code = call.get("code")
        if not isinstance(code, str) or not re.fullmatch("[a-z][a-z_0-9]{0,47}", code):
            code = "codex_call_failed" if call else "tool_unavailable"
        return {**report, "code": code}
    case_id = call.get("case_id")
    if (
        call.get("case_number") != number
        or not case_id
        or (expected_id is not None and case_id != expected_id)
    ):
        return {**report, "code": "case_mismatch"}
    if call.get("mode") != "browser":
        return {**report, "code": "unexpected_mode"}
    if call.get("case_match") is not True or call.get("text_available") is not True:
        return {**report, "code": "text_not_confirmed"}
    pages = call.get("total_pages")
    if type(pages) is not int or pages <= 0:
        return {**report, "code": "invalid_page_count"}
    digest = call.get("saved_sha256")
    data = read_original(digest)
    pdf = inspect_isolated(data, number)
    if pdf["total_pages"] != pages:
        return {**report, "code": "page_count_mismatch"}
    if not pdf["matching_pages"]:
        return {**report, "code": "case_number_not_in_pdf"}
    return {
        **report,
        "ok": True,
        "mode": "browser",
        "provider": call.get("provider"),
        "case_number": number,
        "case_id": case_id,
        "text_available": True,
        "case_match": True,
        "total_pages": pages,
        "saved_sha256": digest,
        "independent_pdf_check": {"sha256_matches": True, "size_bytes": len(data), **pdf},
    }


def main():
    from codex_check import check

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from kad_types import normalize, card_id, KadError

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case_number")
    parser.add_argument("--case-id", help="Ожидаемый UUID дела или ссылка на карточку")
    parser.add_argument("--act-index", type=int, default=1)
    parser.add_argument("--chrome", type=Path, help="Данные ссылки из открытой в Chrome хронологии")
    opts = parser.parse_args()
    try:
        number = normalize(opts.case_number)
        expected_id = card_id(opts.case_id) if opts.case_id else None
    except KadError as exc:
        parser.error(str(exc))
    index = opts.act_index
    args = {"case_number": number, "act_index": index, "max_pages": PAGES}
    if opts.chrome:
        try:
            args["chrome"] = json.loads(opts.chrome.read_text())
            selected = card_id(args["chrome"]["card"])
            if expected_id and selected != expected_id:
                parser.error("Адрес карточки отличается от --case-id.")
            expected_id = selected
        except (OSError, ValueError, TypeError, KeyError, KadError):
            parser.error("Проверьте файл с данными ссылки из Chrome.")
    if index < 1:
        return {"ok": False, "code": "invalid_act_index"}
    try:
        result = asyncio.run(asyncio.wait_for(check("kad_case_act", args), timeout=180))
    except TimeoutError:
        return {"ok": False, "code": "codex_timeout"}
    except Exception:
        return {"ok": False, "code": "codex_error"}
    try:
        return verify(result, index, number, expected_id)
    except ValueError as exc:
        if str(exc) in {"invalid_file", "missing_digest", "hash_mismatch"}:
            return {"ok": False, "code": str(exc)}
    except OSError:
        return {"ok": False, "code": "pdf_unavailable"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": "pdf_timeout"}
    except Exception:
        pass
    return {"ok": False, "code": "pdf_check_failed"}


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    if len(sys.argv) == 4 and sys.argv[1] == "--inspect-stdin":
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_CPU, (12, 12))
        try:
            print(
                json.dumps(
                    inspect_pdf(sys.stdin.buffer.read(LIMIT + 1), sys.argv[2], sys.argv[3] == "1")
                )
            )
        except Exception:
            sys.exit(1)
    else:
        outcome = main()
        print(json.dumps(outcome, ensure_ascii=False, indent=2))
        sys.exit(int(not outcome["ok"]))
