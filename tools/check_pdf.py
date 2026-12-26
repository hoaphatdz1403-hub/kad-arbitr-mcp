"""Stage only a disposable synthetic file, then check Codex. No live PDF requests."""

import sys
import os
import secrets
import asyncio
import hashlib
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from codex_check import check

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_pdf import _sample
from test_client import ACT

from kad_archive import _directory


def main():
    data = _sample(labels=("ABC", "", "Page Three " + secrets.token_hex(8)))
    digest = hashlib.sha256(data).hexdigest()
    folder = Path.home() / ".local/share/kad-arbitr-mcp/pdf"
    directory = _directory(folder)
    try:
        name = digest + ".pdf"
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        with os.fdopen(fd, "wb") as test:
            original = os.fstat(test.fileno())
            test.write(data)
        try:
            return run_check(digest)
        finally:
            current = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if os.path.samestat(original, current):
                os.unlink(name, dir_fd=directory)
    finally:
        os.close(directory)


def run_check(digest):
    result = asyncio.run(
        asyncio.wait_for(check("kad_read_document", dict(url=ACT, saved_sha256=digest)), timeout=60)
    )
    call = result.get("call", {})
    ok = (
        result["ok"]
        and call.get("hash_matches")
        and call.get("synthetic_text_matches")
        and call.get("mode") == "local_copy"
        and call.get("source_verified") is False
        and call.get("pages") == 3
    )
    print(json.dumps(dict(ok=bool(ok), fixture="synthetic", call=call), indent=2))
    return int(not ok)


if __name__ == "__main__":
    raise SystemExit(main())
