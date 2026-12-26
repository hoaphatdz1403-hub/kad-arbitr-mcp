"""Private, content-addressed storage for validated public KAD documents."""

import os
from pathlib import Path
import re
import secrets
import stat
import sys

import kad_pdf
from kad_types import KadError, normalize

__all__ = ["archive_pdf", "match_case"]
_PUNCT = str.maketrans(
    {
        **{c: "-" for c in "‐‑‒–—―−﹣－\xad"},
        **{c: "/" for c in "⁄∕／"},
        **{c: None for c in "\u200b\u200c\u200d\u2060\ufeff"},
    }
)
# A two-digit day on the next line is not the second half of a spaced year.
# Require an actual date format; a bare line break is not evidence of a date.
_NEXT_DATE = (
    r"[^\S\r\n]*[\r\n]\s*(?:0[1-9]|[12]\d|3[01])"
    r"(?:\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)\s+"
    r"|\.(?:0[1-9]|1[0-2])\.)[12]\d{3}\b"
)


def match_case(text: str, number: str) -> bool:
    """Match the complete base docket, including spaced glyphs and 2-digit years."""
    if not isinstance(text, str) or not isinstance(number, str) or len(number) > 100:
        return False
    try:
        target = normalize("".join(number.translate(_PUNCT).split()))
    except KadError:
        return False
    docket, year = target.split("/")

    def spaced(value):
        return r"\s*".join(re.escape(c) for c in value)

    years = spaced(year)
    if normalize(docket + "/" + year[-2:]) == target:
        # A shortened year must not match the first half of a spaced four-digit year.
        years += "|" + spaced(year[-2:]) + rf"(?:(?!\s+\d\s*\d(?!\d))|(?={_NEXT_DATE}))"
    pattern = r"(?<!\w)[АA]\s*" + spaced(docket[1:] + "/") + r"\s*(?:" + years + r")(?!\w)"
    return bool(re.search(pattern, text.translate(_PUNCT), re.I))


def _directory(path: Path) -> int:
    """Open each component without following caller-controlled symlinks."""
    parts = path.absolute().parts
    if len(parts) < 2 or ".." in parts:
        raise KadError("unsafe_archive", "Неверный путь к выделенной папке PDF.")
    # macOS maps its temporary directories through these two OS-owned aliases.
    if sys.platform == "darwin" and parts[1] in ("tmp", "var"):
        parts = ("/", "private", *parts[1:])
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for name in parts[1:]:
            try:
                child = os.open(name, flags, dir_fd=fd)
            except FileNotFoundError:
                try:
                    os.mkdir(name, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise KadError("unsafe_archive", "Папка PDF должна быть доступна только владельцу.")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _publish(directory: int, name: str, data: bytes):
    """Write privately first, then link atomically without replacing any entry."""
    tmp = ".incoming-" + secrets.token_hex(16)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        try:
            os.link(tmp, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        except FileExistsError:
            pass  # Another writer published first. Verify that entry below.
    finally:
        os.unlink(tmp, dir_fd=directory)


def archive_pdf(folder: Path, data: bytes) -> Path:
    """Publish a PDF by digest or return the verified pre-existing file."""
    if not isinstance(data, bytes) or not data[-2048:].rstrip(b"\x00 \r\n\t\f").endswith(b"%%EOF"):
        raise KadError("invalid_pdf", "В документе отсутствует завершающая метка PDF.")
    try:
        digest = kad_pdf.extract_pdf(data, max_pages=1, max_chars=1)["sha256"]
    except ValueError as exc:
        raise KadError("invalid_pdf", str(exc)) from None
    name = digest + ".pdf"
    folder = Path(folder)
    try:
        directory = _directory(folder)
        try:
            try:
                info = os.stat(name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                _publish(directory, name, data)
                info = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                raise KadError("unsafe_archive", "Нужен обычный файл PDF, доступный только владельцу.")
            if not os.path.samestat(os.fstat(directory), folder.stat(follow_symlinks=False)):
                raise KadError("unsafe_archive", "Папка изменилась при сохранении документа.")
            if kad_pdf.saved_pdf(folder, digest) != data:
                raise KadError("archive_conflict", "Сохранённый PDF отличается от полученного.")
        finally:
            os.close(directory)
    except ValueError:
        raise KadError("archive_conflict", "Проверка сохранённого PDF не пройдена.") from None
    except OSError:
        raise KadError(
            "archive_error", "Не удалось безопасно открыть или заполнить папку PDF."
        ) from None
    return folder / name
