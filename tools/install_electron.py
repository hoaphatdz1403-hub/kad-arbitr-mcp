"""Optional macOS Electron runtime for the legacy direct browser tools.

The WebKit batch reader does not need Electron. Run this with Python 3.12.
"""

import argparse
import ctypes
import hashlib
import os
from pathlib import Path
import platform
import subprocess
import sys
from tempfile import TemporaryDirectory


VERSION = "44.10.2"
# package/checksums.json in https://registry.npmjs.org/electron/-/electron-44.10.2.tgz
CHECKSUMS = {
    "arm64": "1ef6142549160fe8572ca989212cb5fc3efd5fade445b5ac25639bfa9408a80d",
    "x64": "846033297c88ec2f9f90cd88cf2d6fc12c52ba4a1797d230c20806dff21a21bb",
}
DITTO = "/usr/bin/ditto"


def publish(source: Path, target: Path):
    """An exclusive rename also protects an existing *empty* directory."""
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(os.fsencode(source), os.fsencode(target), 0x00000004):  # RENAME_EXCL
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), target)


def install(archive: Path | None):
    arch = {"arm64": "arm64", "x86_64": "x64"}.get(platform.machine())
    if sys.platform != "darwin" or not arch:
        raise SystemExit("Требуется macOS на arm64 или x86_64.")
    base = Path.home() / ".local/share/kad-arbitr-mcp"
    destination = base / "runtime"
    if base.is_symlink() or os.path.lexists(destination):
        raise SystemExit("Каталог установки уже содержит runtime или является ссылкой. Изменений нет.")
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    if base.stat().st_uid != os.getuid() or base.stat().st_mode & 0o022:
        raise SystemExit("Требуется личный каталог без права записи для группы и других пользователей.")
    filename = f"electron-v{VERSION}-darwin-{arch}.zip"
    with TemporaryDirectory(prefix=".electron-", dir=base) as work:
        package = Path(work) / filename
        if archive is not None:
            if archive.is_symlink() or not archive.is_file():
                raise SystemExit("Укажите обычный ZIP-файл.")
            # Copy into private staging before hashing. Preserve macOS quarantine metadata.
            subprocess.run([DITTO, "--qtn", str(archive.resolve()), str(package)], check=True)
        else:
            url = f"https://github.com/electron/electron/releases/download/v{VERSION}/{filename}"
            subprocess.run(
                [
                    "/usr/bin/curl", "-q", "--fail", "--location", "--show-error", "--silent",
                    "--proto", "=https", "--proto-redir", "=https", "--max-redirs", "5",
                    "--max-time", "600", "--max-filesize", "314572800", "--output", str(package), url,
                ],
                check=True,
            )
        with package.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != CHECKSUMS[arch]:
            raise SystemExit(f"SHA-256 не совпадает с эталоном {filename}. Установка отменена.")
        stage = Path(work) / "runtime"
        stage.mkdir(mode=0o700)
        subprocess.run([DITTO, "--qtn", "-x", "-k", str(package), str(stage)], check=True)
        binary = stage / "Electron.app/Contents/MacOS/Electron"
        if (stage / "version").read_text().strip() != VERSION or not os.access(binary, os.X_OK):
            raise SystemExit("Не подтверждены версия или исполняемый файл Electron.")
        if not all((stage / f).is_file() for f in ("LICENSE", "LICENSES.chromium.html")):
            raise SystemExit("В архиве отсутствуют лицензии.")
        publish(stage, destination)
    print(f"Установлен Electron {VERSION} ({arch}) в {destination}. SHA-256 {digest}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="Путь к официальному ZIP для автономной установки.")
    os.umask(0o077)
    try:
        install(parser.parse_args().archive)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Установка не завершена. {exc}") from None
