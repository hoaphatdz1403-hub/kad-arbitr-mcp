"""Проверка kad_arbitr через Codex app-server. Модель не вызывается.

python3.12 -B tools/codex_check.py
python3.12 -B tools/codex_check.py --call kad_status
Для другого инструмента kad_* задайте --call и при необходимости --args с JSON.
Ответы инструментов, содержимое аргументов и журналы Codex не печатаются.
"""

from hashlib import sha256
import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import sys
import tomllib

SERVER = "kad_arbitr"
HINTS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")


def start_options():
    # Переопределения действуют только в процессе проверки.
    cmd = [
        "codex",
        "app-server",
        "--stdio",
        "-c",
        "features.apps=false",
        "-c",
        "analytics.enabled=false",
        "-c",
        "check_for_update_on_startup=false",
    ]
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    config = home / "config.toml"
    if config.is_file():
        with config.open("rb") as fp:
            servers = tomllib.load(fp).get("mcp_servers", {})
        for name in servers:
            if name != SERVER and re.fullmatch(r"[A-Za-z0-9_-]+", name):
                cmd.extend(["-c", f"mcp_servers.{name}.enabled=false"])
    return cmd


async def check(tool, args, read_all=False):
    proc = await asyncio.create_subprocess_exec(
        *start_options(),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        limit=8 * 1024 * 1024,
    )
    rid = 0

    async def send(msg):
        proc.stdin.write(json.dumps(msg).encode() + b"\n")
        await proc.stdin.drain()

    async def rpc(method, **params):
        nonlocal rid
        rid += 1
        await send({"method": method, "id": rid, "params": params})
        while line := await proc.stdout.readline():
            reply = json.loads(line)
            if "method" in reply:
                if "id" in reply:
                    raise RuntimeError("Codex запросил встречное действие. Оно не разрешено.")
                continue
            if reply.get("id") != rid:
                continue
            if "error" in reply:
                raise RuntimeError(f"Ошибка Codex при вызове {method}")
            return reply["result"]
        raise RuntimeError(f"Codex закрыл соединение при вызове {method}")

    try:
        await rpc(
            "initialize",
            clientInfo={"name": "kad_check", "version": "1.0"},
            capabilities={"experimentalApi": True},
        )
        await send({"method": "initialized"})
        request = {"serverName": SERVER, "detail": "toolsAndAuthOnly"}
        if tool:
            thread = await rpc(
                "thread/start",
                ephemeral=True,
                sandbox="read-only",
                approvalPolicy="never",
                cwd=os.getcwd(),
            )
            request["threadId"] = thread["thread"]["id"]
        for _ in range(12):
            page = await rpc("mcpServerStatus/list", **request)
            info = next((s for s in page["data"] if s.get("name") == SERVER), None)
            if info and info.get("runtimeStatus") not in {"starting", "notStarted"}:
                break
            await asyncio.sleep(0.5)
        if not info:
            raise RuntimeError("Регистрация kad_arbitr в Codex не найдена.")
        tools = {}
        for name, desc in info.get("tools", {}).items():
            if not re.fullmatch(r"kad_[a-z0-9_]+", name):
                raise RuntimeError("В наборе обнаружено неожиданное имя инструмента.")
            annotations = desc.get("annotations") or {}
            tools[name] = {
                h: annotations.get(h) if type(annotations.get(h)) is bool else None for h in HINTS
            }
        ok = (
            bool(tools)
            and not info.get("toolsError")
            and all(
                t["readOnlyHint"] is (name not in ("kad_case_act", "kad_case_all"))
                and t["destructiveHint"] is False
                for name, t in tools.items()
            )
        )
        report = {
            "server": SERVER,
            "method": "mcpServerStatus/list",
            "runtimeStatus": info.get("runtimeStatus"),
            "tools": tools,
            "ok": ok,
        }
        if tool:
            if not ok or tool not in tools:
                report.update(ok=False, error="Доступный набор инструментов не подтверждён.")
                return report
            result = await rpc(
                "mcpServer/tool/call",
                threadId=request["threadId"],
                server=SERVER,
                tool=tool,
                arguments=args,
            )
            content = result.get("content", [])
            structured = result.get("structuredContent")
            if structured is None and content and content[0].get("type") == "text":
                try:
                    structured = json.loads(content[0]["text"])
                except (ValueError, KeyError):
                    pass
            failed = bool(result.get("isError"))
            call = {
                "method": "mcpServer/tool/call",
                "tool": tool,
                "isError": failed,
                "blocks": len(content),
                "hasStructuredResult": isinstance(structured, (list, dict)),
            }
            if isinstance(structured, dict):
                for key in (
                    "ok",
                    "read_only",
                    "readOnly",
                    "success",
                    "total",
                    "count",
                    "total_pages",
                    "text_available",
                    "case_match",
                    "act_index",
                    "act_count",
                    "size_bytes",
                    "source_verified",
                    "observed",
                    "downloaded",
                    "read",
                    "pdf_pages",
                    "documents_found",
                    "event_count",
                    "archive_access_attempts",
                    "text_chars",
                    "next_page",
                    "last_page",
                    "complete",
                ):
                    if type(structured.get(key)) in {int, bool}:
                        call[key] = structured[key]
                if tool in ("kad_case_all", "kad_batch_status"):
                    if re.fullmatch("[0-9a-f]{32}", str(structured.get("run_id"))):
                        call.update(run_id=structured["run_id"], status=structured.get("status"))
                    if tool == "kad_batch_status" and "document_index" in args:
                        call["received_chars"] = len(structured.get("text", ""))
                        call["next_offset"] = structured.get("next_offset")
                if tool == "kad_case_act" and re.fullmatch(
                    "[a-f0-9]{64}", str(structured.get("saved_sha256", ""))
                ):
                    call["saved_sha256"] = structured["saved_sha256"]
                if tool == "kad_read_document" and "saved_sha256" in args:
                    call["hash_matches"] = structured.get("sha256") == args["saved_sha256"]
                    pages = structured.get("pages") or []
                    call["text_chars"] = sum(len(p.get("text", "")) for p in pages)
                    call["all_text_pages_read"] = (
                        structured.get("truncated") is False
                        and bool(pages)
                        and [p.get("page") for p in pages] == list(range(1, len(pages) + 1))
                        and len(pages) == structured.get("total_pages")
                        and all(p.get("text") and not p.get("truncated", True) for p in pages)
                    )
                    call["synthetic_text_matches"] = (
                        bool(structured.get("pages")) and structured["pages"][0].get("text") == "Акт"
                    )
                for k in ("mode", "provider", "code", "retrieved_at", "checked_at", "version"):
                    if isinstance(structured.get(k), str) and re.fullmatch(
                        r"[a-z_0-9.+:T-]{1,48}", structured[k]
                    ):
                        call[k] = structured[k]
                for k in (
                    "case_numbers",
                    "links",
                    "dates",
                    "documents",
                    "events",
                    "instances",
                    "cases",
                    "courts",
                    "pages",
                ):
                    if isinstance(structured.get(k), list):
                        call[k] = len(structured[k])
                if re.fullmatch(
                    r"[АA]\d{1,3}[А-ЯA-Z]?-\d{1,8}/\d{4}", str(structured.get("case_number"))
                ):
                    call["case_number"] = structured["case_number"]
                if re.fullmatch(
                    r"[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}", str(structured.get("case_id"))
                ):
                    call["case_id"] = structured["case_id"]
                if tool in ("kad_case_all", "kad_batch_status") and structured.get("status") in (
                    "failed",
                    "partial",
                    "interrupted",
                ):
                    failed = True
                failed |= structured.get("ok") is False or structured.get("success") is False
            if read_all and not failed:
                if not structured.get("complete") or structured.get("run_id") != args["run_id"]:
                    raise RuntimeError("Полная выгрузка не подтверждена.")
                run = args["run_id"]
                records = []
                for index in range(1, structured["documents_found"] + 1):
                    offset = 0
                    digest = sha256()
                    chunks = 0
                    while True:
                        reply = await rpc(
                            "mcpServer/tool/call",
                            threadId=request["threadId"],
                            server=SERVER,
                            tool="kad_batch_status",
                            arguments=dict(run_id=run, document_index=index, offset=offset),
                        )
                        part = reply.get("structuredContent") or {}
                        if (
                            reply.get("isError")
                            or not part.get("text")
                            or part.get("run_id") != run
                            or part.get("document", {}).get("index") != index
                            or not part.get("complete")
                        ):
                            raise RuntimeError(f"Ответ по документу {index} не подтверждён.")
                        digest.update(part["text"].encode())
                        chunks += 1
                        offset += len(part["text"])
                        if part["next_offset"] is None:
                            break
                        if part["next_offset"] != offset or offset > 134217728:
                            raise RuntimeError("Получено неверное смещение текста.")
                    item = part["document"]
                    if digest.hexdigest() != item["txt_sha256"] or not item["read_complete"]:
                        raise RuntimeError(f"Не совпадает текст документа {index}.")
                    records.append(
                        dict(
                            index=index,
                            chars_with_page_headers=offset,
                            pages=item["pages"],
                            chunks=chunks,
                            txt_sha256=digest.hexdigest(),
                            verified=True,
                        )
                    )
                call["readback"] = records
                call["verified_texts"] = len(records)
                call["verified_pages"] = sum(r["pages"] for r in records)
                failed |= not records or call["verified_pages"] != structured["pdf_pages"]
            report.update(call=call, ok=not failed and bool(content or structured))
        return report
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), timeout=4)
        except TimeoutError:
            proc.kill()
            await proc.wait()


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--call", help="Один явно выбранный инструмент kad_*")
    parser.add_argument("--args", default="{}", help="JSON-объект для выбранного инструмента")
    parser.add_argument(
        "--read-all", action="store_true", help="Проверить чтение каждого текста через kad_batch_status."
    )
    opt = parser.parse_args()
    if opt.call is not None and not re.fullmatch(r"kad_[a-z0-9_]+", opt.call):
        parser.error("Допустим только инструмент kad_*")
    try:
        args = json.loads(opt.args)
    except ValueError:
        parser.error("Некорректный JSON")
    if not isinstance(args, dict) or (args and opt.call in (None, "kad_status")):
        parser.error("Требуется объект параметров. Для kad_status используется пустой объект.")
    if opt.read_all and (
        opt.call != "kad_batch_status" or "run_id" not in args or "document_index" in args
    ):
        parser.error("Укажите kad_batch_status с параметром run_id.")
    try:
        report = asyncio.run(asyncio.wait_for(check(opt.call, args, opt.read_all), timeout=145))
    except TimeoutError:
        report = {"ok": False, "error": "Codex не завершил проверку за 145 секунд."}
    except RuntimeError as exc:
        report = {"ok": False, "error": str(exc)}
    except (OSError, ValueError, KeyError, TypeError):
        report = {"ok": False, "error": "Не удалось запустить Codex или разобрать ответ."}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
