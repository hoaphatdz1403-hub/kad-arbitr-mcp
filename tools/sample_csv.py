"""Offline replay of synthetic fields. CSV goes to stdout, never to KAD."""

import asyncio
import csv
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    from test_view import VIEW as view

    server = root / "kad_server.py"
    opts = StdioServerParameters(command=sys.executable, args=["-IB", str(server)])
    params = {"case": view["number"], "browser_view": view, "limit": 30}
    async with stdio_client(opts) as streams, ClientSession(*streams) as client:
        await client.initialize()
        records = (await client.call_tool("kad_list_events", params)).structuredContent
        acts = (await client.call_tool("kad_list_documents", params)).structuredContent
        assert records["mode"] == acts["mode"] == "browser_view"
        assert not records["complete"] and not acts["complete"]
        assert records["count"] == len(view["rows"]) and acts["count"] == 1
        assert records["source"] == acts["source"] == view["source"]
        assert records["next_page"] == acts["next_page"] == 2
        assert set(doc["url"] for doc in acts["documents"]) == {
            r[2] for r in view["rows"] if len(r) > 2 and r[2]
        }
    sys.stdout.write("\ufeff")
    dest = csv.writer(sys.stdout, delimiter=";")
    dest.writerow(
        [
            "Дело",
            "Страница КАД",
            "Строка",
            "Дата события",
            "Вид события",
            "Заголовок ссылки",
            "Публикация",
            "Ссылка на PDF",
            "Карточка дела",
            "Источник",
        ]
    )
    for i, item in enumerate(records["events"], 1):
        link = next(iter(item["documents"]), {}).get("url", "")
        row = [
            view["number"],
            f"{view['page']} из {view['last_page']}",
            str(i),
            item["date"],
            item["kind"],
            item["result"],
            item["published"],
            link,
            view["source"],
            "Синтетический пример",
        ]
        assert not any(field.lstrip().startswith(("=", "+", "-", "@")) for field in row)
        dest.writerow(row)


if __name__ == "__main__":
    asyncio.run(main())
