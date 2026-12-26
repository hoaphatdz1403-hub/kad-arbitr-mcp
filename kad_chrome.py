"""Accept only a recently downloaded document from the exact public link Chrome opened."""

from pathlib import Path
import os
import stat
import plistlib
import time
import sys
import subprocess
import re
from urllib.parse import urlsplit, unquote

from kad_types import KadError, pdf_url, normalize
from kad_pdf import extract_pdf
from kad_archive import archive_pdf, match_case

LIMIT = 25 * 1024 * 1024
MAX_AGE = 3600
DOWNLOADS = Path.home() / "Downloads"


def identity(url):
    return tuple(urlsplit(pdf_url(url)).path.lower().split("/")[3:5])


def original(path):
    """Ask macOS for only this file's download provenance, never any browser data."""
    if sys.platform != "darwin":
        raise KadError("unsupported_system", "Нужна macOS с метаданными загрузки Chrome.")
    try:
        result = subprocess.run(
            ["/usr/bin/xattr", "-p", "-s", "-x", "com.apple.metadata:kMDItemWhereFroms", str(path)],
            timeout=4,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        if len(result.stdout) > 64000:
            raise ValueError
        data = plistlib.loads(bytes.fromhex(result.stdout.decode("ascii")))
        if not isinstance(data, list) or not data:
            raise ValueError
        return pdf_url(data[0])
    except (
        ValueError,
        IndexError,
        TypeError,
        OSError,
        subprocess.SubprocessError,
        plistlib.InvalidFileException,
        KadError,
    ):
        raise KadError(
            "unverified_origin", "Не удалось подтвердить адрес загрузки КАД в метаданных macOS."
        ) from None


def receive(url, number):
    url = pdf_url(url)
    name = unquote(urlsplit(url).path.rsplit("/", 1)[1])
    prefix = normalize(number).replace("/", "-").casefold().replace("а", "a")
    if not name.casefold().replace("а", "a").startswith(prefix + "_"):
        raise KadError("mismatch", "Имя файла КАД не соответствует заданному номеру дела.")
    pattern = re.compile(re.escape(name[:-4]) + r"(?: \([1-9][0-9]{0,3}\))?\.pdf", re.I)
    try:
        fd = os.open(DOWNLOADS, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise KadError("downloads_unavailable", "Нет доступа к обычной папке Загрузки macOS.") from None
    try:
        options = []
        for item in os.listdir(fd):
            if not pattern.fullmatch(item):
                continue
            try:
                info = os.stat(item, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode) and -5 <= time.time() - info.st_mtime <= MAX_AGE:
                options.append((info.st_mtime_ns, item))
        problem = KadError(
            "download_pending",
            "В Загрузках нет свежей копии выбранного PDF КАД. Проверьте сохранение в Chrome.",
        )
        for _, item in sorted(options, reverse=True)[:8]:
            try:
                file = os.open(item, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                with os.fdopen(file, "rb") as f:
                    info = os.fstat(file)
                    if not (
                        stat.S_ISREG(info.st_mode)
                        and info.st_uid == os.getuid()
                        and info.st_nlink == 1
                        and 0 < info.st_size <= LIMIT
                    ):
                        raise KadError("invalid_download", "Нужен обычный PDF не более 25 МиБ.")
                    path = DOWNLOADS / item
                    if not os.path.samestat(info, path.lstat()):
                        raise ValueError
                    try:
                        source = original(path)
                    except KadError as e:
                        problem = e
                        continue
                    if identity(source) != identity(url):
                        problem = KadError(
                            "origin_mismatch",
                            "Идентификаторы документа или дела в метаданных отличаются от ссылки.",
                        )
                        continue
                    data = f.read(LIMIT + 1)
                    after = path.lstat()
                    if (
                        not os.path.samestat(info, after)
                        or info.st_ctime_ns != after.st_ctime_ns
                        or len(data) != info.st_size
                    ):
                        raise ValueError
                    # A second "save link" may yield an HTML response under a PDF
                    # name. It must not mask an earlier, completed viewer download.
                    if not data[:1024].lstrip(b" \t\n\r\xef\xbb\xbf").startswith(b"%PDF-") or not data[
                        -2048:
                    ].rstrip(b"\x00 \r\n\t\f").endswith(b"%%EOF"):
                        problem = KadError(
                            "invalid_pdf",
                            "Вместо полного PDF получена другая страница или неполный файл.",
                        )
                        continue
                    return data, source
            except (OSError, ValueError):
                raise KadError(
                    "invalid_download", "Не удалось безопасно прочитать завершённую загрузку."
                ) from None
        raise problem
    finally:
        os.close(fd)


def read_verified(data, number, folder, params):
    first = params.get("first_page", 1)
    try:
        report = extract_pdf(data, first, params.get("max_pages", 3), params.get("max_chars", 12000))
        proof = report
        if first != 1 or not any(match_case(p["text"], number) for p in report["pages"][:3]):
            proof = extract_pdf(data, 1, 3, 40000)
    except ValueError as e:
        raise KadError("invalid_pdf", str(e)) from None
    matches = [p["page"] for p in proof["pages"][:3] if match_case(p["text"], number)]
    if not matches:
        raise KadError(
            "case_not_confirmed",
            "В тексте первых страниц PDF не подтверждён номер дела. Возможен скан. Экземпляр не добавлен в архив.",
        )
    path = archive_pdf(folder, data)
    return dict(
        **report, case_match=True, matching_pages=matches, saved_sha256=path.stem, saved_path=str(path)
    )
