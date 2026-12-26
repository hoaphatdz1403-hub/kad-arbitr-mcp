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


async def follow_batch(result, request_status, expected_run=None):
    """No replay of the start RPC, even when a browser or the client disconnects."""
    number = None
    while not result.get("isError"):
        state = result.get("structuredContent") or {}
        key = state.get("run_id")
        if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}", key):
            raise RuntimeError("Сервер не вернул идентификатор запуска.")
        if expected_run is None:
            expected_run = key
        if number is None:
            number = state.get("case_number")
        if (
            key != expected_run or not number or number != state.get("case_number")
            or state.get("empty_at_start") is not True or state.get("archive_access_attempts") != 0
        ):
            raise RuntimeError("Не подтверждены номер дела или происхождение выгрузки.")
        phase = state.get("status")
        if phase not in {
            "searching", "search", "card", "chronology", "reading", "recovering", "checking",
            "completed", "partial", "failed", "interrupted",
        }:
            raise RuntimeError("Неизвестное состояние выгрузки.")
        print(f"{key} {phase} {int(state.get('read', 0))}/{int(state.get('documents_found', 0))}",
              flush=True, file=sys.stderr)
        if phase in {"completed", "partial", "failed", "interrupted"}:
            if (phase == "completed") != (state.get("complete") is True):
                raise RuntimeError("Состояние выгрузки противоречит признаку полноты.")
            break
        await asyncio.sleep(15)
        result = await request_status(key)
    return result


async def check(tool, args, read_all=False, follow=False):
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
            if follow:
                async def request_status(key):
                    return await rpc(
                        "mcpServer/tool/call", threadId=request["threadId"], server=SERVER,
                        tool="kad_batch_status", arguments={"run_id": key, "limit": 1},
                    )
                result = await follow_batch(result, request_status, args.get("run_id"))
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
                    "instances",
                    "references",
                    "browser_sessions",
                    "empty_at_start",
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
                    for key in ("chronology", "recoveries", "short_forms"):
                        if isinstance(structured.get(key), list):
                            call[key] = len(structured[key])
                    if isinstance(structured.get("identity"), dict):
                        identity = structured["identity"]
                        call["identity_counts"] = {
                            k: v for k, v in identity["counts"].items()
                            if k in {"match", "mixed", "mismatch", "unknown"} and type(v) is int
                        }
                        call["review_indices"] = [n for n in identity["review_indices"] if type(n) is int]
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
                for k in ("mode", "provider", "code", "retrieved_at", "checked_at", "version", "connector_version"):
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
                if not structured.get("complete") or (
                    "run_id" in args and structured.get("run_id") != args["run_id"]
                ):
                    raise RuntimeError("Полная выгрузка не подтверждена.")
                run = structured["run_id"]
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
                    if "identity" in structured:
                        mark = item["identity"]
                        review = index in call["review_indices"]
                        if (
                            mark not in call["identity_counts"]
                            or review != (mark in {"mixed", "mismatch"})
                            or item["review_required"] is not review
                            or item["exclude_from_findings"] is not review
                            or (index in structured["identity"]["excluded_indices"]) != review
                        ):
                            raise RuntimeError(f"Не подтверждена отметка документа {index}.")
                    records.append(
                        dict(
                            index=index,
                            chars_with_page_headers=offset,
                            pages=item["pages"],
                            chunks=chunks,
                            txt_sha256=digest.hexdigest(),
                            verified=True,
                            identity=item.get("identity"),
                            exclude_from_findings=item.get("exclude_from_findings"),
                        )
                    )
                if "identity" in structured:
                    from collections import Counter
                    if dict(Counter(i["identity"] for i in records)) != call["identity_counts"]:
                        raise RuntimeError("Сводка совпадений расходится с документами.")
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
    parser.add_argument(
        "--follow", action="store_true",
        help="Дождаться завершения одного запуска kad_case_all или kad_batch_status.",
    )
    parser.add_argument(
        "--export", type=Path, metavar="НОВАЯ_ПАПКА",
        help="Дождаться завершения, перечитать тексты через MCP и проверить экспорт с ZIP.",
    )
    opt = parser.parse_args()
    if opt.export is not None:
        if (os.path.lexists(opt.export) or os.path.lexists(str(opt.export) + ".zip")
                or not opt.export.parent.is_dir()):
            parser.error("Укажите новую папку и свободное имя ZIP в существующем каталоге.")
        opt.follow = opt.read_all = True
    if opt.call is not None and not re.fullmatch(r"kad_[a-z0-9_]+", opt.call):
        parser.error("Допустим только инструмент kad_*")
    try:
        args = json.loads(opt.args)
    except ValueError:
        parser.error("Некорректный JSON")
    if not isinstance(args, dict) or (args and opt.call in (None, "kad_status")):
        parser.error("Требуется объект параметров. Для kad_status используется пустой объект.")
    if (opt.read_all or opt.follow) and not (
        (opt.call == "kad_batch_status" and "run_id" in args and "document_index" not in args)
        or (opt.call == "kad_case_all" and "case_number" in args and opt.follow)
    ):
        parser.error("Для пакетного режима нужен kad_batch_status с run_id или kad_case_all с --follow.")
    try:
        report = asyncio.run(asyncio.wait_for(
            check(opt.call, args, opt.read_all, opt.follow),
            timeout=9000 if opt.follow else (1800 if opt.read_all else 145),
        ))
        if opt.export is not None and report["ok"]:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from export_batch import export, Invalid, KadError
            call = report["call"]
            run = Path.home() / ".local/share/kad-arbitr-mcp/runs" / call["run_id"]
            try:
                report["export"] = export(run, None, opt.export.absolute())
            except (Invalid, KadError, OSError, ValueError, TypeError, KeyError):
                report.update(ok=False, error="Проверка или сохранение экспорта не удались.")
    except TimeoutError:
        report = {"ok": False, "error": "Истекло время ожидания Codex. Проверьте статус по run_id."}
    except RuntimeError as exc:
        report = {"ok": False, "error": str(exc)}
    except (OSError, ValueError, KeyError, TypeError):
        report = {"ok": False, "error": "Не удалось запустить Codex или разобрать ответ."}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
