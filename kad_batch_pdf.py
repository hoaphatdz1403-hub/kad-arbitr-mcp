"""Validate fresh PDF response bytes and publish one PDF/text pair. No archive lookup."""

from contextlib import contextmanager, ExitStack
from hashlib import sha256
from itertools import chain, islice
import os
from pathlib import Path
import secrets

from kad_archive import _directory, match_case
from kad_pdf import extract_pdf
from kad_types import KadError, normalize


def _pages(data, digest):
    """A partial last page in a shared window gets its own full budget next time."""
    first, total = 1, None
    while total is None or first <= total:
        try:
            result = extract_pdf(data, first, 10, 40000)
        except ValueError as exc:
            raise KadError("invalid_pdf", str(exc)) from None
        if total is None:
            total = result["total_pages"]
        if (
            not 1 <= total <= 10000
            or result["sha256"] != digest
            or result["first_page"] != first
            or result["total_pages"] != total
            or not result["pages"]
        ):
            raise KadError("invalid_pdf", "Не подтверждены содержимое или число страниц PDF.")
        start = first
        for p in result["pages"]:
            if p["page"] != first or first > total:
                raise KadError("invalid_pdf", "Нарушена нумерация страниц PDF.")
            truncated = p["truncated"] or len(p["text"]) != p["page_chars"]
            if truncated and first != start:
                break
            yield first, total, p["text"], truncated
            first += 1


@contextmanager
def _stage(directory):
    name = ".incoming-" + secrets.token_hex(16)
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as fp:
            yield name, fp
    finally:
        os.unlink(name, dir_fd=directory)


def _publish(pdf_dir, txt_dir, pdf_tmp, txt_tmp, pdf_name, txt_name):
    # Exclusive links also reject dangling symlinks. Roll back only our own new file.
    os.link(pdf_tmp, pdf_name, src_dir_fd=pdf_dir, dst_dir_fd=pdf_dir, follow_symlinks=False)
    try:
        os.link(txt_tmp, txt_name, src_dir_fd=txt_dir, dst_dir_fd=txt_dir, follow_symlinks=False)
    except BaseException:
        if os.path.samestat(
            os.stat(pdf_name, dir_fd=pdf_dir, follow_symlinks=False),
            os.stat(pdf_tmp, dir_fd=pdf_dir, follow_symlinks=False),
        ):
            os.unlink(pdf_name, dir_fd=pdf_dir)
        raise


def process_pdf(data: bytes, number: str, output: Path, index: int) -> dict:
    """Only the caller's fresh response bytes are eligible. Output is a private run directory."""
    number = normalize(number)
    if type(index) is not int or not 1 <= index <= 99999999:
        raise KadError("invalid_arguments", "Неверный номер файла.")
    if not isinstance(data, bytes) or not data[-2048:].rstrip(b"\x00 \r\n\t\f").endswith(b"%%EOF"):
        raise KadError("invalid_pdf", "Нет завершающей метки PDF.")
    digest = sha256(data).hexdigest()
    pages = _pages(data, digest)
    proof = list(islice(pages, 3))
    if not any(match_case(p[2], number) for p in proof):
        raise KadError(
            "case_not_confirmed", "Номер дела не подтверждён в первых трёх страницах PDF. Возможен скан."
        )

    pdf_name, txt_name = f"{index:04d}.pdf", f"{index:04d}.txt"
    txt_digest = sha256()
    warnings = []
    chars = 0
    total = proof[0][1]
    try:
        with ExitStack() as stack:
            root = Path(output)

            # Open each component with O_NOFOLLOW and require a private, user-owned directory.
            def private(path):
                directory = _directory(path)
                stack.callback(os.close, directory)
                return directory

            private(root)
            pdf_dir, txt_dir = private(root / "PDF"), private(root / "Тексты")
            pdf_tmp, pdf = stack.enter_context(_stage(pdf_dir))
            txt_tmp, txt = stack.enter_context(_stage(txt_dir))
            pdf.write(data)
            for page, _, text, truncated in chain(proof, pages):
                notice = ""
                if truncated:
                    notice = "Текст обрезан из-за лимита чтения страницы."
                elif not text.strip():
                    notice = "Нет извлекаемого текста. Возможен скан, OCR не выполнялся."
                if notice:
                    warnings.append(f"Страница {page}. {notice}")
                chars += len(text)
                body = f"--- Страница {page} из {total} ---\n{text}\n"
                if notice:
                    body += f"[{notice}]\n"
                encoded = (body + "\n").encode("utf-8")
                txt.write(encoded)
                txt_digest.update(encoded)
            for fp in (pdf, txt):
                fp.flush()
                os.fsync(fp.fileno())
            _publish(pdf_dir, txt_dir, pdf_tmp, txt_tmp, pdf_name, txt_name)
    except FileExistsError:
        raise KadError(
            "archive_conflict", "Файл уже существует. Существующие файлы не используются."
        ) from None
    except OSError:
        raise KadError("archive_error", "Не удалось безопасно сохранить PDF и текст.") from None

    complete = not warnings
    short = total == 1 and len("".join(proof[0][2].split())) < 250
    if short:
        warnings.append("Очень короткий текст. Возможен бланк без содержания судебного акта.")
    return dict(
        sha256=digest,
        txt_sha256=txt_digest.hexdigest(),
        pdf="PDF/" + pdf_name,
        txt="Тексты/" + txt_name,
        pages=total,
        chars=chars,
        read_complete=complete,
        short_form=short,
        warnings=warnings,
        size_bytes=len(data),
    )
