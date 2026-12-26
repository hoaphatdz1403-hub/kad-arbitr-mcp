"""Проверка stdio-клиента SDK. Сеть нужна только при явном --live."""

import argparse
import asyncio
import json
import logging
import os
from pathlib import Path
import re
import sys
from datetime import timedelta

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kad_types import normalize, KadError

NUMBER = "А999-88888888/2024"
CARD = "https://kad.arbitr.ru/Card/11111111-1111-4111-8111-111111111111"
TIMEOUT = 125
ERRORS = (
    "verification_required",
    "limited",
    "site_unavailable",
    "network_error",
    "network",
    "timeout",
    "schema_changed",
    "missing_filter",
    "invalid_document",
    "invalid_case",
    "invalid_arguments",
    "invalid_params",
    "validation_error",
    "invalid_input",
    "bad_arguments",
    "invalid_parameter",
    "browser_error",
    "not_found",
    "case_not_found",
    "duplicate",
    "browser_unavailable",
    "http_error",
)
LOCAL = [
    ("kad_case_all", {"case_number": "bad"}, True),
    ("kad_case_all", {"case_number": NUMBER, "path": "/tmp"}, True),
    ("kad_batch_status", {"run_id": "../bad"}, True),
    ("kad_status", {}, False),
    ("kad_search", {}, True),
    ("kad_read_document", {"url": "https://example.invalid/no.pdf"}, True),
    ("kad_status", {"unknown_field": 1}, True),
    ("kad_case_act", {"case_number": "bad"}, True),
    (
        "kad_case_act",
        {
            "case_number": NUMBER,
            "chrome": {"url": "https://example.invalid/doc.pdf", "act_count": 1, "card": CARD},
        },
        True,
    ),
    ("kad_case_act", {"case_number": NUMBER, "act_index": 0}, True),
    ("kad_case_act", {"case_number": NUMBER, "path": "not-a-supported-parameter"}, True),
]


def summarize(result, number):
    payload = result.structuredContent
    chunks = [c.text for c in result.content if c.type == "text"]
    if payload is None and chunks:
        try:
            payload = json.loads(chunks[0])
        except ValueError:
            pass
    data = payload if isinstance(payload, dict) else {}
    text = (" ".join(chunks) + " " + json.dumps(data, ensure_ascii=False)).lower()
    failed = (
        result.isError
        or data.get("ok") is False
        or bool(data.get("error"))
        or data.get("status") in ("error", "verification_required", "limited", "site_unavailable")
    )
    tag = next((s for s in ERRORS if re.search(r"(?<!\w)" + s + r"(?!\w)", text)), None)
    if not tag and ("captcha" in text or "капч" in text or "проверку в браузере" in text):
        tag = "verification_required"
    if failed or (not data and tag in {"verification_required", "limited", "site_unavailable"}):
        if not tag and ("validation" in text or "additional properties" in text):
            tag = "validation_error"
        return {"error": tag or "tool_error"}
    out = {"blocks": len(result.content)}
    if number and number.lower() in text.replace("a", "а"):
        out["case_number"] = number
    for row in [data, data.get("data"), data.get("result"), data.get("case")]:
        if not isinstance(row, dict):
            continue
        for key in ("courts", "cases", "items", "events", "documents", "instances", "results"):
            if isinstance(row.get(key), list):
                out[key] = len(row[key])
        for key in ("total", "count"):
            if type(row.get(key)) is int:
                out[key] = row[key]
    return out


async def check(script, live, report):
    command, args = sys.executable, ["-B", str(script.resolve())]
    if not live and Path("/usr/bin/sandbox-exec").exists():
        command, args = (
            "/usr/bin/sandbox-exec",
            ["-p", "(version 1)(allow default)(deny network*)", command, *args],
        )
    server = StdioServerParameters(command=command, args=args)
    with open(os.devnull, "w") as log:
        async with stdio_client(server, errlog=log) as streams:
            async with ClientSession(
                *streams, read_timeout_seconds=timedelta(seconds=TIMEOUT)
            ) as session:
                await session.initialize()
                report["initialized"] = True
                tools = (await session.list_tools()).tools
                report["tools"] = len(tools)
                report["read_only"] = sum(
                    bool(
                        t.annotations
                        and t.annotations.readOnlyHint is True
                        and t.annotations.destructiveHint is False
                    )
                    for t in tools
                )
                plan = LOCAL + (
                    [
                        ("kad_courts", {}, False),
                        ("kad_search", {"case_number": live}, False),
                        ("kad_get_case", {"case": live}, False),
                    ]
                    if live
                    else []
                )
                report["local_archive"] = [
                    t.name
                    for t in tools
                    if t.annotations
                    and t.annotations.readOnlyHint is False
                    and t.annotations.destructiveHint is False
                ]
                if (
                    set(report["local_archive"]) != {"kad_case_act", "kad_case_all"}
                    or len(tools) != report["read_only"] + 2
                    or not {name for name, _, _ in plan} <= {t.name for t in tools}
                ):
                    report["error"] = "tool_inventory"
                    return
                for name, params, expected_error in plan:
                    item = {"tool": name, "expected_error": expected_error, "pass": False}
                    report["checks"].append(item)
                    async with asyncio.timeout(TIMEOUT):
                        result = await session.call_tool(name, params)
                    item.update(summarize(result, live))
                    error = item.get("error")
                    valid = bool(error) == expected_error
                    if error in {
                        "verification_required",
                        "limited",
                        "network_error",
                        "network",
                        "site_unavailable",
                        "timeout",
                        "browser_error",
                        "http_error",
                    }:
                        valid = False
                    if not expected_error:
                        valid &= bool(result.content or result.structuredContent)
                        if name in {"kad_search", "kad_get_case"}:
                            valid &= item.get("case_number") == live
                        if name == "kad_courts":
                            valid &= item.get("courts", item.get("count", item.get("total", 1))) > 0
                    item["pass"] = valid
                    if not valid:
                        return
                report["ok"] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--live", metavar="CASE_NUMBER", help="Проверить сайт по указанному номеру")
    args = parser.parse_args()
    if args.live is not None:
        try:
            args.live = normalize(args.live)
        except KadError as exc:
            parser.error(str(exc))
    logging.disable(logging.CRITICAL)
    report = {"ok": False, "live": bool(args.live), "checks": []}
    try:
        asyncio.run(check(args.server, args.live, report))
    except Exception as exc:
        while isinstance(exc, BaseExceptionGroup):
            exc = exc.exceptions[0]
        report["error"] = "timeout" if isinstance(exc, TimeoutError) else type(exc).__name__
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(not report["ok"])


if __name__ == "__main__":
    sys.exit(main())
