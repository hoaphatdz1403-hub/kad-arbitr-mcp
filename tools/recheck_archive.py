"""Повторно прочитать сохранённый PDF через Codex без обращения к КАД."""

import argparse
import asyncio
import sys
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kad_types import normalize, pdf_url, KadError
from check_case import inspect_isolated, read_original
from codex_check import check


async def read_act(number, url, digest):
    proof = inspect_isolated(read_original(digest), number)
    args = dict(url=url, saved_sha256=digest, max_pages=10, max_chars=40000)
    result = await asyncio.wait_for(check("kad_read_document", args), timeout=90)
    call = result.get("call", {})
    call.pop("synthetic_text_matches", None)
    ok = (
        result["ok"]
        and call.get("mode") == "local_copy"
        and call.get("source_verified") is False
        and call.get("hash_matches")
        and call.get("all_text_pages_read")
        and call.get("pages") == proof["total_pages"]
        and bool(proof["matching_pages"])
    )
    return dict(ok=bool(ok), case_number=number, sha256=digest, check=proof, call=call)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case_number")
    parser.add_argument("url", help="Ссылка на оригинал PDF в КАД")
    parser.add_argument("saved_sha256", help="SHA-256 локальной копии из kad_case_act")
    opts = parser.parse_args()
    try:
        report = await read_act(normalize(opts.case_number), pdf_url(opts.url), opts.saved_sha256)
    except (ValueError, OSError, KadError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(not report["ok"])


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
