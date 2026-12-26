"""Bounded text extraction from an in-memory KAD response. No URL or filename input."""

import hashlib
import io
import json
import logging
from pathlib import Path
import subprocess
import sys

__all__ = ["extract_pdf"]
_MAX_BYTES = 25 * 1024**2
_TIMEOUT = 45
_PROFILE = """
(version 1)
(allow default)
(deny network*)
(deny file-write*)
(deny process-fork)
(deny file-read-data (subpath "/Users") (subpath "/Volumes"))
(allow file-read-data (subpath (param "venv")) (subpath (param "python"))
                      (literal (param "worker")))
"""


def extract_pdf(data: bytes, first_page: int = 1, max_pages: int = 3, max_chars: int = 12000) -> dict:
    """Extract a 1-based page window. A scan may lack text even in a valid PDF."""
    if not isinstance(data, bytes) or not data:
        raise ValueError("Требуются непустые байты PDF.")
    if len(data) > _MAX_BYTES:
        raise ValueError("Размер PDF превышает 25 МиБ.")
    if not data[:1024].lstrip(b" \t\n\r\xef\xbb\xbf").startswith(b"%PDF-"):
        raise ValueError("У ответа нет заголовка PDF. Проверьте доступ к документу.")
    for name, value, limit in (
        ("first_page", first_page, 10000),
        ("max_pages", max_pages, 10),
        ("max_chars", max_chars, 40000),
    ):
        if type(value) is not int or not 1 <= value <= limit:
            raise ValueError(f"{name} должно быть целым числом от 1 до {limit}.")

    worker = str(Path(__file__).resolve())
    cmd = [sys.executable, "-IB", worker, str(first_page), str(max_pages), str(max_chars)]
    if sys.platform == "darwin":
        cmd = [
            "/usr/bin/sandbox-exec",
            "-D",
            "venv=" + sys.prefix,
            "-D",
            "python=" + sys.base_prefix,
            "-D",
            "worker=" + worker,
            "-p",
            _PROFILE,
            *cmd,
        ]
    # Cold sandbox starts can exceed the usual wall time. Keep the child's
    # CPU and memory limits; retry once using the same bytes, never the URL.
    for attempt in range(2):
        try:
            proc = subprocess.run(
                cmd,
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=_TIMEOUT,
                cwd="/",
                env={"LC_ALL": "en_US.UTF-8"},
                check=True,
            )
            result = json.loads(proc.stdout)
            break
        except subprocess.TimeoutExpired:
            if attempt:
                raise ValueError("Превышено время чтения PDF. Попробуйте одну страницу.") from None
        except (OSError, subprocess.CalledProcessError, ValueError):
            raise ValueError("Не удалось запустить или завершить изолированное чтение PDF.") from None
    if "error" in result:
        raise ValueError(result["error"])
    result.update(size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    return result


def _read(data, first, count, budget):
    import pypdf

    pypdf.overwrite_configuration(
        page_tree_maximum_entries=10000,
        zlib_maximum_output_length=16 * 1024**2,
        stream_decoding_work_maximum_length=48 * 1024**2,
        stream_parsing_work_maximum_count=500000,
    )
    pdf = pypdf.PdfReader(io.BytesIO(data), strict=False)
    if pdf.is_encrypted:
        return {"error": "PDF зашифрован. Чтение защищённых документов не поддерживается."}
    total = len(pdf.pages)
    if not total:
        return {"error": "В документе нет доступных страниц."}
    if first > total:
        return {"error": f"Страница {first} отсутствует. Всего страниц — {total}."}
    pages = []
    for number in range(first, min(total + 1, first + count)):
        if budget <= 0:
            break
        text = (pdf.pages[number - 1].extract_text() or "").replace("\x00", "").strip()
        text = text.encode("utf-8", "replace").decode("utf-8")
        chunk = text[:budget]
        pages.append(
            {
                "page": number,
                "text": chunk,
                "text_available": bool(text),
                "truncated": len(text) > budget,
                "page_chars": len(text),
            }
        )
        budget -= len(chunk)
    last = pages[-1]["page"]
    empty = [p["page"] for p in pages if not p["text_available"]]
    output = {
        "first_page": first,
        "total_pages": total,
        "pages": pages,
        "next_page": last + 1 if last < total else None,
        "truncated": pages[-1]["truncated"] or last < min(total, first + count - 1),
        "pages_without_text": empty,
        "text_available": len(empty) < len(pages),
    }
    if empty:
        output["text_notice"] = (
            "Некоторые страницы не содержат извлекаемого текста. Возможен скан, OCR не выполнялся."
        )
    if pages[-1]["truncated"]:
        output["retry_page"] = last
    return output


def saved_pdf(folder, digest: str) -> bytes:
    """Read only one explicitly staged digest-named file. Do not follow links."""
    import os
    import re
    import stat

    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Нужна контрольная сумма SHA-256 строчными буквами.")
    try:
        directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(digest + ".pdf", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
            with os.fdopen(fd, "rb") as fp:
                st = os.fstat(fp.fileno())
                if (
                    not stat.S_ISREG(st.st_mode)
                    or st.st_nlink != 1
                    or st.st_uid != os.getuid()
                    or not 0 < st.st_size <= _MAX_BYTES
                ):
                    raise ValueError("Нужен отдельный обычный файл PDF размером до 25 МиБ.")
                data = fp.read(_MAX_BYTES + 1)
        finally:
            os.close(directory)
    except OSError:
        raise ValueError("Экземпляр акта с такой суммой не доступен в выделенной папке pdf.") from None
    if len(data) > _MAX_BYTES or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Содержимое файла не соответствует контрольной сумме.")
    return data


if __name__ == "__main__":
    import resource

    logging.disable(logging.CRITICAL)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2,) * 2)
    try:
        response = _read(sys.stdin.buffer.read(_MAX_BYTES + 1), *map(int, sys.argv[1:]))
    except ImportError:
        response = {"error": "Модуль pypdf недоступен в окружении коннектора."}
    except Exception:
        response = {
            "error": "Не удалось прочитать PDF. Файл повреждён, слишком сложен или формат не поддерживается."
        }
    print(json.dumps(response, ensure_ascii=True))
