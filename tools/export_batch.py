"""Export a single fresh, successful, independently verified KAD run. No network."""

import csv
from datetime import datetime, timedelta, timezone
from hashlib import file_digest
from html import escape
import io
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from urllib.parse import quote
from zipfile import ZipFile, ZIP_DEFLATED

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_batch_run import Invalid, KadError, check, directory, regular, require


def cell(s):
    """Quote formula starters even after whitespace, controls and spreadsheet normalisation."""
    value = " ".join(str(s).replace("\x00", "").split())
    if value.lstrip("\ufeff\u200b ").startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
        return "'" + value
    return value


def describe(d):
    positions = d["positions"]
    primary = next((p for p in positions if not p.get("header")), positions[0])
    locations = []
    for p in positions:
        place = "заголовок" if p.get("header") else f"стр. {p['page']}, строка {p['row']}"
        locations.append(f"Инстанция {p['instance']}, {place}")
    title = primary.get("title") or next(
        (p["title"] for p in positions if p.get("title")), "Судебный акт"
    )
    return primary, " · ".join(locations), title


def spreadsheet(m):
    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter=";", quoting=csv.QUOTE_ALL)
    writer.writerow(
        [
            "№ файла",
            "Дело",
            "Дата события КАД",
            "Публикация КАД",
            "Заголовок",
            "Инстанция",
            "Страница КАД",
            "Строка",
            "Все позиции в карточке",
            "Страниц в PDF",
            "Символов",
            "Байт PDF",
            "Примечания",
            "PDF",
            "Текст",
            "Ссылка в КАД",
            "Адрес загрузки",
            "Карточка дела",
            "UUID документа",
            "SHA-256 PDF",
            "SHA-256 текста",
            "Получено UTC",
        ]
    )
    for d in m["documents"]:
        p, places, title = describe(d)
        writer.writerow(
            map(
                cell,
                [
                    d["index"],
                    m["case_number"],
                    p.get("date", ""),
                    p.get("published", ""),
                    title,
                    p["instance"],
                    p.get("page", ""),
                    p.get("row", ""),
                    places,
                    d["pages"],
                    d["chars"],
                    d["size_bytes"],
                    " ".join(d["warnings"]),
                    d["pdf"],
                    d["txt"],
                    d["url"],
                    d["source"],
                    m["card_url"],
                    d["document_id"],
                    d["sha256"],
                    d["txt_sha256"],
                    d["received_at"],
                ],
            )
        )
    return out.getvalue().encode("utf-8-sig")


STYLE = """
:root{font:16px/1.56 -apple-system,BlinkMacSystemFont,'Segoe UI',Arial,sans-serif;
color:#182e3b;background:#f0f3f3;--green:#006358;--sub:#516570;--line:#d6e1df}
*{box-sizing:border-box}body{margin:0}main{margin:2rem auto;padding:clamp(1rem,5vw,4rem);
max-width:1100px;background:#fff;border-top:6px solid var(--green);overflow-wrap:anywhere}
h1{font:normal clamp(2rem,5vw,3.2rem)/1.2 Georgia,serif;margin:.7rem 0}h2{font-size:1.05rem;
line-height:1.4;margin:0}a{color:var(--green);text-underline-offset:3px}a:hover{color:#8a4311}
nav,.row,.links,.filters{display:flex;gap:.6rem 1.2rem;align-items:center;flex-wrap:wrap}
.row{justify-content:space-between;border-bottom:1px solid var(--line);padding-bottom:.8rem}
.row,aside,small,footer,.filters{font-size:.9rem;color:var(--sub)}nav{margin:1.25rem 0}
dl{display:flex;flex-wrap:wrap;gap:1rem;background:#eff7f4;padding:1.2rem}
dl div{flex:1;min-width:110px;display:flex;flex-direction:column-reverse}
dt{color:var(--sub);font-size:.88rem}dd{margin:0;color:var(--green);font:2rem Georgia,serif}
.filters{margin-top:1.5rem;padding:.9rem 0;border-block:1px solid var(--line)}
input,button{color:inherit;font:inherit;border:1px solid #9db1b5;border-radius:5px;background:white}
input[type=search]{padding:.6rem;min-width:12rem;width:100%}.query{flex:1;min-width:14rem}
button{padding:.55rem .85rem;cursor:pointer}.entry{padding:1.35rem 0;display:grid;
grid-template-columns:10rem minmax(0,1fr);gap:.9rem;border-bottom:1px solid var(--line)}
.entry small{display:block;margin:.35rem 0}.links{margin-top:.7rem;font-size:.92rem}
.badge{font-weight:600;color:#8a4311;font-size:.9rem;background:#fff4e6;padding:.4rem .65rem}
footer{margin-top:1.3rem}[hidden]{display:none!important}
@media(max-width:660px){main{margin:0}.entry{display:block}.entry h2{margin-top:.6rem}}
@media print{.filters,nav{display:none}.entry{break-inside:avoid}main{margin:0;padding:0}}
"""

SCRIPT = """
const byId=id=>document.getElementById(id);
const norm=s=>s.toLowerCase().replace(/ё/g,'е').replace(/\\s+/g,' ').trim();
const entries=Array.from(document.querySelectorAll('.entry'),el=>[el,norm(el.textContent+' '+el.id)]);
function filter(){
  const terms=norm(byId('q').value).split(' ');
  let n=0;
  for(const [el,s] of entries){
    el.hidden=(byId('short').checked && !el.classList.contains('short')) || !terms.every(t=>s.includes(t));
    if(!el.hidden)n++;
  }
  byId('count').textContent=n ? n+' из '+entries.length : 'Совпадений нет';
}
byId('q').addEventListener('input',filter);
byId('short').addEventListener('change',filter);
byId('clear').addEventListener('click',()=>{byId('q').value='';byId('short').checked=false;filter()});
byId('controls').hidden=false;
filter();
"""


def html_index(m, verified):
    cards = []
    for d in m["documents"]:
        p, places, title = describe(d)
        date = escape(p.get("date") or "Дата не указана")
        publication = escape(p.get("published") or "")
        warning = (
            '<p class="badge">Короткий текст. Проверьте содержание оригинала.</p>'
            if d["short_form"]
            else ""
        )
        cards.append(f"""
<article class="entry{" short" if warning else ""}" id="doc-{d["index"]:04d}">
 <div><strong>{date}</strong><small>№ {d["index"]:04d} · {d["pages"]} стр.</small></div>
 <div><h2>{escape(title)}</h2><small>{escape(places)}</small>
 <small>{publication}</small>{warning}
 <div class="links"><a href="{quote(d["pdf"])}">Открыть PDF</a>
 <a href="{quote(d["txt"])}">Текст</a><a rel="noreferrer" href="{escape(d["url"])}">Оригинал КАД ↗</a></div></div>
</article>""")
    number = escape(m["case_number"])
    finished = datetime.fromisoformat(m["finished_at"]).astimezone(timezone(timedelta(hours=3)))
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Материалы дела {number}</title><style>{STYLE}</style></head>
<body><main><header><div class="row"><b>КАРТОТЕКА АРБИТРАЖНЫХ ДЕЛ</b>
<span>Выгрузка от {finished:%d.%m.%Y в %H:%M} МСК</span></div>
<h1>Дело {number}</h1>
<nav><a rel="noreferrer" href="{escape(m["card_url"])}">Карточка КАД ↗</a>
<a href="Реестр.csv">Реестр CSV</a><a href="Проверка.json">Итоги проверки</a>
<a href="manifest.json">Данные выгрузки</a></nav>
<dl><div><dt>Документов</dt><dd>{verified["documents"]}</dd></div>
<div><dt>Страниц PDF</dt><dd>{verified["pdf_pages"]}</dd></div>
<div><dt>Страниц КАД</dt><dd>{verified["chronology_pages"]}</dd></div>
<div><dt>Событий</dt><dd>{verified["events"]}</dd></div></dl></header>
<aside>Указаны даты событий в КАД. Порядок файлов соответствует первому появлению ссылок в выгрузке.
Повторы объединены по идентификатору документа. Тексты сверены с PDF постранично.
Электронные подписи не проверялись.</aside>
<div class="filters" id="controls" hidden><label class="query"><input type="search" id="q"
aria-label="Поиск по указателю" placeholder="Название, дата, номер файла или позиция"></label>
<label><input type="checkbox" id="short"> Только короткие тексты ({len(m["short_forms"])})</label>
<button id="clear">Сбросить</button><output id="count" aria-live="polite"></output></div>
{"".join(cards)}
<footer>Сохраните структуру папок, чтобы локальные ссылки работали без интернета.
Оригиналы и карточка открываются на сайте КАД.</footer></main>
<script>{SCRIPT}</script></body></html>""".encode()


def write_new(path, data):
    with path.open("xb") as out:
        out.write(data)


def export(run, report, dest):
    archive = dest.with_name(dest.name + ".zip")
    require(not os.path.lexists(dest) and not os.path.lexists(archive), "destination_exists")
    require(not dest.resolve().is_relative_to(run.resolve()), "destination_inside_run")
    with directory(report.parent) as parent, regular(parent, report.name, 4 * 1024**2) as fp:
        report_data = fp.read()
        stats = json.loads(report_data)
    require(stats["ok"] is True, "check_failed")
    with TemporaryDirectory(prefix=".kad-release-", dir=dest.parent) as work:
        stage = Path(work) / "files"
        stage.mkdir(mode=0o700)
        files = ["manifest.json", "Проверка.json", "Реестр.csv", "index.html"]
        with directory(run) as root, regular(root, "manifest.json", 64 * 1024**2) as fp:
            raw = fp.read()
            m = json.loads(raw)
            require(
                m["run_id"] == run.name
                and m["input_policy"] == "fresh_browser_only"
                and m["empty_at_start"] is True
                and m["status"] == "completed"
                and m["complete"] is True
                and m["archive_access_attempts"] == 0,
                "not_a_fresh_run",
            )
            write_new(stage / "manifest.json", raw)
            for folder, suffix, limit in [("PDF", ".pdf", 25), ("Тексты", ".txt", 128)]:
                (stage / folder).mkdir(mode=0o700)
                with directory(folder, root) as src:
                    for index in range(1, len(m["documents"]) + 1):
                        name = f"{index:04d}{suffix}"
                        rel = folder + "/" + name
                        with (
                            regular(src, name, limit * 1024**2) as source,
                            (stage / rel).open("xb") as out,
                        ):
                            shutil.copyfileobj(source, out)
                        files.append(rel)
        # Re-validate the actual copies independently before exposing them under their final names.
        verified = check(stage, {})
        require(verified == stats, "check_report_mismatch")
        write_new(stage / "Проверка.json", report_data)
        write_new(stage / "Реестр.csv", spreadsheet(m))
        write_new(stage / "index.html", html_index(m, verified))
        temp_zip = Path(work) / "export.zip"
        with ZipFile(temp_zip, "x", compression=ZIP_DEFLATED) as z:
            for name in files:
                z.write(stage / name, arcname=name)
        with ZipFile(temp_zip) as z:
            require(z.namelist() == files and z.testzip() is None, "zip_check_failed")
        with temp_zip.open("rb") as stream:
            checksum = file_digest(stream, "sha256").hexdigest()
        # All publications are exclusive. Existing paths, including links, never get replaced.
        dest.mkdir(mode=0o700)
        try:
            for sub in ("PDF", "Тексты"):
                (dest / sub).mkdir(mode=0o700)
            for name in files:
                os.link(stage / name, dest / name, follow_symlinks=False)
            os.link(temp_zip, archive, follow_symlinks=False)
        except BaseException:
            for name in files:
                target = dest / name
                if target.exists() and os.path.samestat(target.lstat(), (stage / name).lstat()):
                    target.unlink()
            for folder in (dest / "PDF", dest / "Тексты", dest):
                try:
                    folder.rmdir()
                except OSError:
                    pass
            raise
    return dict(
        ok=True,
        folder=str(dest),
        zip=str(archive),
        entries=len(files),
        documents=verified["documents"],
        pages=verified["pdf_pages"],
        zip_sha256=checksum,
    )


if __name__ == "__main__":
    os.umask(0o077)
    try:
        require(len(sys.argv) == 4, "expected_run_folder_check_json_new_folder")
        result = export(*map(Path, sys.argv[1:]))
    except Invalid as e:
        result = dict(ok=False, error=str(e))
    except KadError as e:
        result = dict(ok=False, error=e.code)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        result = dict(ok=False, error=type(e).__name__)
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(0 if result["ok"] else 1)
