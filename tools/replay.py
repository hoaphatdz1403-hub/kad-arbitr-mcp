"""Replay synthetic fields through a new Codex app-server. No site access."""

import asyncio, json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from codex_check import check
from test_view import VIEW as view
from kad_types import ROOT

search = {
    "source": ROOT + "/",
    "page": 1,
    "total": 1,
    "rows": [[view["number"], view["source"], "01.04.2024", "Учебный суд"]],
}
card = {k: v for k, v in view.items() if k not in ["page", "last_page", "rows"]}
query = {"case": view["number"], "browser_view": view, "limit": 30}
checks = [
    ("kad_search", {"browser_view": search, "case_number": view["number"]}, {"cases": 1, "total": 1}),
    (
        "kad_get_case",
        {"case": view["number"], "browser_view": card},
        {"case_id": view["source"].split("/")[-1]},
    ),
    ("kad_list_events", query, {"events": 2, "count": 2}),
    ("kad_list_documents", query, {"documents": 1, "count": 1}),
    (
        "kad_parse_view",
        {"source": view["source"], "text": "\n".join([view["number"], *view["rows"][0]])},
        {"dates": 2, "links": 1},
    ),
]


async def main():
    results = []
    for name, params, expect in checks:
        r = await asyncio.wait_for(check(name, params), timeout=60)
        c = r.get("call", {})
        passed = (
            r["ok"]
            and r["runtimeStatus"] == "connected"
            and c.get("mode") == ("supplied_text" if name == "kad_parse_view" else "browser_view")
            and all(c.get(k) == v for k, v in expect.items())
        )
        results.append({"pass": passed, **c})
    report = {"ok": all(x["pass"] for x in results), "source": view["source"], "calls": results}
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return int(not report["ok"])


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
