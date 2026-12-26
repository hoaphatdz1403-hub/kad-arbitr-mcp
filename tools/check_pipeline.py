"""Exercise the CLI, local Codex, MCP, worker, fallback subprocess and ZIP on synthetic data.

Run with the project's Python on macOS. No live KAD requests or model calls.
"""

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile


def require(condition):
    if not condition:
        raise RuntimeError("Unexpected pipeline state")


def simulate():
    # Invoked from the temporary server directory by the actual background worker.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_batch import CASE, CARD, index, link, pdf

    def send(**message):
        print(json.dumps(message), flush=True)

    require(sys.argv[1] == CASE)
    for phase in ("search", "card"):
        send(type="progress", phase=phase)
    if len(sys.argv) == 2:
        send(type="progress", phase="chronology")
        info = index()
        info["provider"] = "webkit"
        for pos, page in enumerate(info["pages"]):
            page.update(
                numbers=[1, 2] if pos < 2 else [],
                entries=[f"event {pos}.{row}" for row in range(page["events"])],
            )
            if pos > 0:
                page["end"] = dict(
                    visited=page["page"], witnessed=page["page"] - 1,
                    stable=False, abbreviated=False, petition=False,
                )
        send(**info)
        send(**pdf(1))
        send(**pdf(2))
        send(type="error", code="unexpected_html", phase="download")
        return 1
    require(sys.argv[2:] == ["--resume"])
    expected = dict(card=CARD, documents=[dict(index=i, url=link(i)["url"]) for i in (3, 4)])
    require(json.load(sys.stdin) == expected)
    send(**pdf(3))
    send(**pdf(4))
    send(type="end", count=2)
    return 0


def check(home):
    root = Path(__file__).resolve().parents[1]
    server = home / ".local/share/kad-arbitr-mcp/server"
    server.mkdir(parents=True)
    for source in [*root.glob("kad_*.py"), root / "test_batch.py", root / "test_pdf.py"]:
        shutil.copyfile(source, server / source.name)
    stub = server / "synthetic.py"
    shutil.copyfile(__file__, stub)
    command = shlex.join([sys.executable, "-IB", str(stub)])
    worker = server / "kad-webkit"
    worker.write_text('#!/bin/sh\nexec ' + command + ' "$@"\n')
    worker.chmod(0o700)
    codex = home / ".codex"
    codex.mkdir()
    (codex / "config.toml").write_text(
        '[mcp_servers.kad_arbitr]\ncommand = ' + json.dumps(sys.executable)
        + '\nargs = ' + json.dumps(["-I", "-B", str(server / "kad_server.py")])
        + '\ntool_timeout_sec = 125\n[mcp_servers.kad_arbitr.env]\nHOME = '
        + json.dumps(str(home)) + '\n'
    )
    result = subprocess.run(
        [sys.executable, "-IB", str(root / "tools/codex_check.py"), "--call", "kad_case_all",
         "--args", json.dumps(dict(case_number="А00-765432/2020", wait_seconds=1)),
         "--export", str(home / "result")],
        check=True, timeout=240, cwd=home, stdout=subprocess.PIPE,
        env=dict(PATH=os.environ["PATH"], HOME=str(home), CODEX_HOME=str(codex)),
    )
    report = json.loads(result.stdout)
    require(report["ok"] and report["call"]["verified_texts"] == 4)
    with ZipFile(home / "result.zip") as archive:
        require(archive.testzip() is None)
        manifest = json.loads(archive.read("manifest.json"))
        require(json.loads(archive.read("Проверка.json"))["ok"])
        require(manifest["complete"] and manifest["browser_sessions"] == 2)
        require([d["browser_session"] for d in manifest["documents"]] == [1, 1, 2, 2])
        require(manifest["recoveries"][0]["next_index"] == 3)
        require(manifest["archive_access_attempts"] == 0)
    print(json.dumps(dict(ok=True, synthetic=True, sessions=2, resumed_at=3, documents=4)))


if __name__ == "__main__":
    os.umask(0o077)
    if Path(__file__).name == "synthetic.py":
        sys.exit(simulate())
    with tempfile.TemporaryDirectory(prefix="kad-test-") as tmp:
        check(Path(tmp).resolve())
