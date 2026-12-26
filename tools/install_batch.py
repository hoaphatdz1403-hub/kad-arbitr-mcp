"""Install the built components on macOS. Existing files are backed up before replacement."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import tempfile
import tomllib

os.umask(0o077)
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--register", action="store_true", help="Register a new local Codex server")
parser.add_argument("--no-skill", action="store_true", help="Do not install the Codex skill")
args = parser.parse_args()
src = Path(__file__).resolve().parents[1]
base = Path.home() / ".local/share/kad-arbitr-mcp"
python = base / "venv/bin/python"
server = base / "server"
codex = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().absolute()
conf = codex / "config.toml"
backup = base / "backups" / datetime.now().strftime("before-update-%Y%m%d-%H%M%S-%f")
if not python.is_file() or not (src / "kad-webkit").is_file():
    raise SystemExit("Сначала выполните bash install.sh")
files = [
    "kad-webkit",
    "kad_archive.py",
    "kad_identity.py",
    "kad_batch.py",
    "kad_batch_pdf.py",
    "kad_chrome.py",
    "kad_client.py",
    "kad_download.py",
    "kad_pdf.py",
    "kad_server.py",
    "kad_types.py",
    "kad_view.py",
    "browser.cjs",
    "gate.cjs",
]
updates = [(src / name, server / name) for name in files]
if not args.no_skill:
    updates.extend(
        (src / "kad-chrome" / name, codex / "skills/kad-chrome" / name)
        for name in ("SKILL.md", "agents/openai.yaml")
    )


def replace(target, data, mode=0o600):
    if target.is_symlink() or any(
        p.is_symlink() for p in target.parents if p not in {Path("/tmp"), Path("/var")}
    ):
        raise SystemExit(f"Отказ от записи по символической ссылке {target}")
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if target.exists():
        if target.read_bytes() == data and (mode != 0o700 or os.access(target, os.X_OK)):
            return
        backup.mkdir(exist_ok=True, parents=True, mode=0o700)
        shutil.copy2(target, backup / target.name)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        tmp.write(data)
        os.fchmod(tmp.fileno(), mode)
    os.replace(tmp.name, target)
    print("Установлен", target.name)


new_config = None
if args.register:
    if conf.is_symlink():
        raise SystemExit("Регистрация в символьной ссылке запрещена.")
    original = conf.read_bytes() if conf.exists() else b""
    settings = tomllib.loads(original.decode())
    existing = settings.get("mcp_servers", {}).get("kad_arbitr")
    values = dict(
        command=str(python), args=["-I", "-B", str(server / "kad_server.py")], tool_timeout_sec=125
    )
    if existing is None:
        section = "\n[mcp_servers.kad_arbitr]\n" + "".join(
            f"{key} = {json.dumps(val, ensure_ascii=False)}\n" for key, val in values.items()
        )
        new_config = original + section.encode()
        settings.setdefault("mcp_servers", {})["kad_arbitr"] = values
        if tomllib.loads(new_config.decode()) != settings:
            raise SystemExit("Не удалось проверить настройки.")
    elif existing.get("command") != values["command"] or existing.get("args") != values["args"]:
        raise SystemExit("Уже зарегистрирован другой kad_arbitr. Конфигурация сохранена без изменений.")

for source, target in updates:
    if source.is_symlink() or not source.is_file():
        raise SystemExit(f"Недоступен компонент {source.name}")
for source, target in updates:
    replace(target, source.read_bytes(), 0o700 if target.name == "kad-webkit" else 0o600)
if new_config is not None:
    if (conf.read_bytes() if conf.exists() else b"") != original:
        raise SystemExit("Настройки изменились во время установки. Регистрация остановлена.")
    replace(conf, new_config)
if backup.exists():
    print("Резервная копия", backup)
print("Сервер", server / "kad_server.py")
