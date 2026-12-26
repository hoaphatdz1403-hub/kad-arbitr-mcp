"""Build a self-contained WebKit worker. Only repository scripts are embedded."""

import json, os, tempfile, subprocess
from pathlib import Path

root = Path(__file__).resolve().parents[1]
os.umask(0o077)
with tempfile.TemporaryDirectory(dir=root) as tmp:
    dst = Path(tmp) / "Embedded.swift"
    chrono = (root / "chrono.cjs").read_text().split("module.exports =")[0]
    assert "async function collectChronology(" in chrono
    batch = (root / "batch_page.js").read_text()
    dst.write_text(
        "let scriptChronology="
        + json.dumps(chrono, ensure_ascii=False)
        + "\nlet scriptBatch="
        + json.dumps(batch, ensure_ascii=False)
        + "\n"
    )
    result = Path(tmp) / "kad-webkit"
    subprocess.run(
        [
            "/usr/bin/swiftc",
            "-parse-as-library",
            "-O",
            str(root / "KadBatch.swift"),
            str(dst),
            "-o",
            str(result),
        ],
        check=True,
    )
    result.chmod(0o700)
    os.replace(result, root / "kad-webkit")
