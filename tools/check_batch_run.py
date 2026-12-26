"""Read-only, offline verifier for one explicit fresh-run folder. Print only aggregate JSON."""

from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys
from urllib.parse import urlsplit

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kad_archive import match_case
from kad_pdf import extract_pdf
from kad_types import KadError, card_url, normalize, pdf_url


class Invalid(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Invalid(reason)


def count(n, minimum=1):
    require(type(n) is int and n >= minimum, "invalid_count")
    return n


@contextmanager
def directory(path, parent=None):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def regular(folder, name, limit):
    # File names come solely from fixed templates, never from manifest paths.
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(fd, "rb") as file:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and 0 < st.st_size <= limit, "unsafe_file")
        yield file
        current = os.stat(name, dir_fd=folder, follow_symlinks=False)
        require(os.path.samestat(st, current) and st.st_ctime_ns == current.st_ctime_ns, "file_changed")


def check_files(pdfs, texts, d, number, n):
    pdf_name, txt_name = f"{n:04d}.pdf", f"{n:04d}.txt"
    require(d["pdf"] == "PDF/" + pdf_name and d["txt"] == "Тексты/" + txt_name, "path_mismatch")
    with regular(pdfs, pdf_name, 25 * 1024**2) as file:
        data = file.read(25 * 1024**2 + 1)
    require(count(d["network_bytes"]) == len(data) == count(d["size_bytes"]), "size_mismatch")
    require(sha256(data).hexdigest() == d["sha256"], "pdf_hash")
    require(data[-2048:].rstrip(b"\x00 \r\n\t\f").endswith(b"%%EOF"), "pdf_eof")
    pages = count(d["pages"])
    require(pages <= 10000, "page_limit")
    digest, chars, matched, short = sha256(), 0, False, False
    with regular(texts, txt_name, 128 * 1024**2) as file:
        for page in range(1, pages + 1):
            # Independent one-page calls avoid relying on the batch reader's window logic.
            try:
                result = extract_pdf(data, first_page=page, max_pages=1, max_chars=40000)
            except ValueError:
                raise Invalid("pdf_reparse") from None
            require(result["total_pages"] == pages and len(result["pages"]) == 1, "page_count")
            item = result["pages"][0]
            require(
                item["page"] == page and not item["truncated"] and not result["truncated"], "truncated"
            )
            text = item["text"]
            require(text.strip() and item["page_chars"] == len(text), "page_without_text")
            if page <= 3:
                matched |= match_case(text, number)
            if pages == 1:
                short = len("".join(text.split())) < 250
            expected = f"--- Страница {page} из {pages} ---\n{text}\n\n".encode("utf-8")
            raw = file.read(len(expected))
            require(raw == expected, "text_or_page_marker_mismatch")
            digest.update(raw)
            chars += len(text)
        require(not file.read(1), "extra_text")
    require(digest.hexdigest() == d["txt_sha256"], "text_hash")
    require(matched, "case_not_confirmed")
    require(chars == count(d["chars"]), "char_count")
    require(d["short_form"] is short and bool(d["warnings"]) == short, "warning_mismatch")
    return short


def check(folder, progress):
    with directory(folder) as root:
        with regular(root, "manifest.json", 64 * 1024**2) as file:
            manifest = json.load(file)
        run_id = manifest["run_id"]
        require(re.fullmatch("[a-f0-9]{32}", run_id), "invalid_run_id")
        if re.fullmatch("[a-f0-9]{32}", folder.name):
            require(folder.name == run_id, "run_mismatch")
        docs = manifest["documents"]
        require(isinstance(docs, list), "invalid_documents")
        for n, doc in enumerate(docs, 1):
            progress["index"] = n
            require(count(doc["index"]) == n, "index_gap")
            require(doc["status"] == "read" and doc["read_complete"] is True, "incomplete_document")
            require(doc["fresh"] is True and doc["http_status"] == 200, "not_fresh")
        progress.clear()
        require(manifest["status"] == "completed" and manifest["complete"] is True, "unfinished")
        require(count(manifest["archive_access_attempts"], 0) == 0, "archive_access_attempts")
        require(
            manifest["audit"]["blocked_archive_access"] == 0
            and manifest["empty_at_start"] is True
            and manifest["input_policy"] == "fresh_browser_only"
            and manifest["provider"] == "webkit",
            "not_fresh",
        )
        for field in ("documents_found", "downloaded", "read"):
            require(count(manifest[field]) == len(docs), "document_count")
        number = normalize(manifest["case_number"])
        card = card_url(manifest["card_url"])
        require(card == manifest["card_url"], "card_url")
        started, finished = (
            datetime.fromisoformat(manifest[key]) for key in ("started_at", "finished_at")
        )
        chronology, counts = {}, Counter()
        for p in manifest["chronology"]:
            i, j = count(p["instance"]), count(p["page"])
            require(i in {len(counts), len(counts) + 1} and j == counts[i] + 1, "chronology_gap")
            counts[i] += 1
            chronology[i, j] = count(p["events"])
        require(len(counts) == count(manifest["instances"]), "instance_count")
        require(sum(chronology.values()) == count(manifest["event_count"]), "event_count")
        page_docs, page_links, ids, short_forms = defaultdict(set), Counter(), set(), []
        references = 0
        with directory("PDF", root) as pdfs, directory("Тексты", root) as texts:
            for n, d in enumerate(docs, 1):
                progress["index"] = n
                require(started <= datetime.fromisoformat(d["received_at"]) <= finished, "receipt_time")
                for field in ("url", "source"):
                    url = pdf_url(d[field], card)
                    require(url == d[field], "noncanonical_url")
                    require(urlsplit(url).path.split("/")[4].lower() == d["document_id"], "document_id")
                require(d["document_id"] not in ids, "duplicate_document")
                ids.add(d["document_id"])
                require(isinstance(d["positions"], list) and d["positions"], "missing_position")
                for ref in d["positions"]:
                    references += 1
                    i = count(ref["instance"])
                    require(i in counts, "unknown_instance")
                    if ref.get("header") is True:
                        require("row" not in ref and "page" not in ref, "invalid_header")
                    else:
                        key = (i, count(ref["page"]))
                        require(
                            key in chronology and count(ref["row"]) <= chronology[key], "unknown_row"
                        )
                        page_docs[key].add(n)
                        page_links[key] += 1
                if check_files(pdfs, texts, d, number, n):
                    short_forms.append(n)
            progress.clear()
            for fd, suffix in ((pdfs, ".pdf"), (texts, ".txt")):
                names = {name for name in os.listdir(fd) if name.lower().endswith(suffix)}
                require(
                    names == {f"{n:04d}{suffix}" for n in range(1, len(docs) + 1)}, "unexpected_files"
                )
        for p in manifest["chronology"]:
            key = (p["instance"], p["page"])
            require(count(p["documents"], 0) == len(page_docs[key]), "page_document_count")
            require(count(p["links"], 0) == page_links[key], "page_link_count")
        require(references == count(manifest["references"]), "reference_count")
        require(short_forms == manifest["short_forms"], "short_forms")
        pages, chars = sum(d["pages"] for d in docs), sum(d["chars"] for d in docs)
        require(count(manifest["pdf_pages"]) == pages, "total_pages")
        require(count(manifest["text_chars"]) == chars, "total_chars")
        hashes = len({d["sha256"] for d in docs})
        warnings = []
        if hashes < len(ids):
            warnings.append("duplicate_pdf_content")
        if short_forms:
            warnings.append("short_form_review")
        return dict(
            ok=True,
            instances=len(counts),
            chronology_pages=len(chronology),
            events=sum(chronology.values()),
            references=references,
            documents=len(ids),
            pdf_hashes=hashes,
            pdf_pages=pages,
            text_chars=chars,
            archive_access_attempts=manifest["archive_access_attempts"],
            pdf_bytes=sum(d["size_bytes"] for d in docs),
            short_forms=short_forms,
            warnings=warnings,
        )


def main():
    progress = {}
    try:
        require(len(sys.argv) == 2, "expected_one_run_folder")
        result = check(Path(sys.argv[1]), progress)
    except Invalid as exc:
        result = dict(ok=False, error=str(exc), **progress)
    except KadError as exc:
        result = dict(ok=False, error=exc.code, **progress)
    except OSError:
        result = dict(ok=False, error="unavailable_or_unsafe_path", **progress)
    except (KeyError, IndexError, ValueError, TypeError, AttributeError, RecursionError):
        result = dict(ok=False, error="invalid_manifest", **progress)
    print(json.dumps(result, separators=(",", ":")))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
