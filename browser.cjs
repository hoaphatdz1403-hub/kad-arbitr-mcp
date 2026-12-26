'use strict';
// Renderer has no Node or bridge. The main process only invokes the fixed readers below.
const { app, BrowserWindow, session } = require('electron');
const fs = require('node:fs');
const { HOME, permits, docIdentity } = require('./gate.cjs');
const runtime = process.env.KAD_TEMP;
app.setPath('userData', runtime);
app.setPath('sessionData', runtime);
app.dock?.hide();
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
let completedSearch = false,
  selected = null;
const fail = (code, message) => {
  throw Object.assign(new Error(message), { code });
};
let active = '',
  win,
  space,
  done = false;
function end(data) {
  if (done) return;
  done = true;
  process.stdout.write(JSON.stringify(data) + '\n', () => {
    win?.destroy();
    app.exit(0);
  });
}
function read(fn, arg = null) {
  return win.webContents.executeJavaScript('(' + fn.toString() + ')(' + JSON.stringify(arg) + ')');
}
async function show(url) {
  try {
    await win.loadURL(url);
  } catch (e) {
    if (e.code !== 'ERR_ABORTED')
      fail('network_error', 'КАД не загрузился. Проверьте соединение с сайтом.');
  }
}
async function inspect() {
  const s = await read(() => ({
    text: document.body?.innerText?.slice(0, 2800) || '',
    number: document.querySelector('.js-case-header-case_num')?.innerText?.trim() || '',
    count: [...document.querySelectorAll('#b-cases a.num_case')].filter((e) => e.getClientRects().length)
      .length,
    nr: [...document.querySelectorAll('h2,h3,p,span,div')].some(
      (e) =>
        e.childElementCount < 2 &&
        e.getClientRects().length &&
        /по вашему запросу дел не найдено/i.test(e.innerText || ''),
    ),
    challenge: !!document.querySelector(
      'iframe[src*="captcha" i], input[placeholder*="код с картинки" i]',
    ),
  }));
  if (
    s.challenge ||
    /капч[ауи]|подтвердите,? что вы|введите (код|символы) с (картинки|изображения)|я не робот|captcha|проверку безопасности/i.test(
      s.text,
    )
  )
    fail('verification_required', 'КАД запросил проверку в браузере. Данные не получены.');
  if (/слишком много запросов|превышен.*лимит|доступ ограничен/i.test(s.text))
    fail('limited', 'КАД временно ограничил доступ.');
  if (/технические работы|сервис временно недоступен/i.test(s.text))
    fail('site_unavailable', 'КАД сообщил о временной недоступности.');
  return s;
}
async function until(check, seconds, reason) {
  const deadline = Date.now() + seconds * 1000;
  do {
    try {
      const state = await inspect();
      if (await check(state)) return state;
    } catch (err) {
      if (err.code) throw err;
    }
    await wait(600);
  } while (Date.now() < deadline);
  if (
    await read(
      () =>
        !document.body?.innerText?.trim() && !!document.querySelector('script[src*="pravocaptcha" i]'),
    )
  )
    fail('verification_required', 'КАД открыл страницу проверки доступа без данных карточки.');
  fail('unconfirmed', reason);
}
async function goCard(url) {
  active = 'card';
  await show(url);
  await until((s) => s.number, 26, 'КАД не показал номер дела. Проверьте карточку в обычном браузере.');
}
async function search(q) {
  active = 'search';
  await show(HOME + '/');
  await until(
    async () =>
      await read(() => !!document.querySelector('input[placeholder*="А50-5568"],#sug-cases input')),
    12,
    'Не найдена публичная форма КАД.',
  );
  await wait(1800);
  await read(() => {
    const e = document.querySelector('.b-promo_notification-popup-close');
    if (e?.getClientRects().length) e.click();
  });
  const ready = await read((filters) => {
    const put = (el, val) => {
      if (!el || !el.getClientRects().length) return false;
      el.focus();
      el.value = val;
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
      el.blur();
      return el.value === val;
    };
    if (
      filters.case_number &&
      !put(
        document.querySelector('input[placeholder*="А50-5568"],#sug-cases input'),
        filters.case_number,
      )
    )
      return false;
    if (
      filters.participant &&
      !put(
        document.querySelector('textarea[placeholder*="ИНН"],#sug-participants textarea'),
        filters.participant,
      )
    )
      return false;
    const dates = [...document.querySelectorAll('input[placeholder="дд.мм.гггг"]')].filter(
      (e) => e.getClientRects().length,
    );
    for (const [i, key] of ['date_from', 'date_to'].entries()) {
      if (filters[key] && !put(dates[i], filters[key].split('-').reverse().join('.'))) return false;
    }
    const btn = [...document.querySelectorAll('button')].find(
      (e) => e.getClientRects().length && e.innerText.trim() === 'Найти',
    );
    if (!btn) return false;
    btn.click();
    return true;
  }, q);
  if (!ready) fail('schema_changed', 'КАД изменил форму или не принял заданные параметры.');
  let s = await until(
    (s) => s.count || s.nr,
    25,
    'Форма КАД не подтвердила результат. Нельзя делать вывод об отсутствии дел.',
  );
  if (s.nr && !s.count) {
    if (!completedSearch) fail('unconfirmed', 'Сайт не подтвердил завершение поиска.');
    if (q.page > 1) fail('page_unavailable', 'Нет запрошенной страницы КАД.');
    return { ok: true, total: 0, rows: [], more: false, page: 1 };
  }
  if (q.page > 1) {
    const old = await read(() => document.querySelector('#b-cases a.num_case')?.href);
    const clicked = await read((n) => {
      const a = [...document.querySelectorAll('#pages a, .b-pager a, .b-pages a')].find(
        (e) => e.getClientRects().length && e.innerText.trim() === String(n),
      );
      if (!a) return false;
      a.click();
      return true;
    }, q.page);
    if (!clicked) fail('page_unavailable', 'Ссылка на запрошенную страницу недоступна в навигации КАД.');
    await until(
      async (s) =>
        s.count &&
        (await read((prev) => document.querySelector('#b-cases a.num_case')?.href !== prev, old)),
      18,
      'КАД не подтвердил переход на следующую страницу.',
    );
  }
  return await read((n) => {
    const rows = [...document.querySelectorAll('#b-cases a.num_case')]
      .filter((a) => a.getClientRects().length)
      .map((a) => ({
        href: a.href,
        label: a.innerText,
        cells: [...a.closest('tr').cells].map((d) => d.innerText),
      }));
    const count = document.body.innerText.match(/Найдено\s+([0-9 \u00a0]+)\s+дел/i);
    const more = [...document.querySelectorAll('#pages a, .b-pager a, .b-pages a')].some(
      (el) => Number(el.innerText.trim()) > n,
    );
    return { ok: true, rows, total: count ? Number(count[1].replace(/\s/g, '')) : null, more, page: n };
  }, q.page);
}
async function card(url, expand, page) {
  await goCard(url);
  await wait(1000);
  if (expand) {
    const clicked = await read(() => {
      const c = [...document.querySelectorAll('.b-chrono-item-header .js-collapse')].find(
        (e) => e.getClientRects().length && e.title?.includes('полной хронологией'),
      );
      if (
        c &&
        ![...document.querySelectorAll('.js-chrono-item')].some((x) => x.getClientRects().length)
      ) {
        c.click();
        return true;
      }
      return false;
    });
    if (clicked)
      await until(
        async () =>
          await read(() =>
            [...document.querySelectorAll('.js-chrono-item')].some((e) => e.getClientRects().length),
          ),
        22,
        'КАД не подтвердил загрузку хронологии.',
      );
  }
  if (expand && page > 1) {
    const prior = await read((n) => {
      const pager = [...document.querySelectorAll('.js-chrono-pagination')].find(
        (x) => x.getClientRects().length && !x.closest('.js-case-sides_paginator'),
      );
      const btn =
        pager &&
        [...pager.querySelectorAll('li.js-chrono-pagination-pager-item')].find(
          (x) => x.getClientRects().length && x.innerText.trim() === String(n),
        );
      const first = [...document.querySelectorAll('.js-chrono-item')].find(
        (x) => x.getClientRects().length,
      );
      if (!btn || !first) return null;
      const previous = first.innerText.slice(0, 600);
      btn.click();
      return previous;
    }, page);
    if (prior === null) fail('page_unavailable', 'Ссылка на страницу хронологии не видна.');
    await until(
      async () =>
        await read(
          ([n, old]) => {
            const pager = [...document.querySelectorAll('.js-chrono-pagination')].find(
              (x) => x.getClientRects().length && !x.closest('.js-case-sides_paginator'),
            );
            const current = pager && [...pager.querySelectorAll('.js-chrono-pagination-pager-item--active')]
              .find((x) => x.getClientRects().length);
            const first = [...document.querySelectorAll('.js-chrono-item')].find(
              (x) => x.getClientRects().length,
            );
            return (
              current?.innerText.trim() === String(n) && first && first.innerText.slice(0, 600) !== old
            );
          },
          [page, prior],
        ),
      18,
      'Не подтверждена смена страницы хронологии.',
    );
  }
  const r = await read(() => {
    const take = (sel, e = document) =>
      [...e.querySelectorAll(sel)].filter((x) => x.getClientRects().length);
    const text = (e, sel) => (take(sel, e)[0]?.innerText || '').trim();
    const links = (e) =>
      take('a[href*=".pdf" i]', e).map((a) => ({
        title: a.innerText.trim().slice(0, 900),
        url: a.href,
      }));
    const event = (e) => ({
      date: text(e, '.case-date'),
      kind: text(e, '.case-type'),
      details: text(e, '.additional-info').slice(0, 850),
      subject: text(e, '.case-subject').slice(0, 700),
      result: text(e, '.js-case-result,.b-case-result').slice(0, 1200),
      published: text(e, '.b-case-publish_info').slice(0, 300),
      documents: links(e),
    });
    // The participants list reuses chronology pager classes.
    const pager = take('.js-chrono-pagination').find((x) => !x.closest('.js-case-sides_paginator'));
    const nums = (pager ? take('li', pager) : [])
      .map((x) => Number(x.innerText.trim()))
      .filter((n) => n > 0);
    const page = (pager && Number(text(pager, '.js-chrono-pagination-pager-item--active'))) || 1;
    return {
      ok: true,
      page,
      last_page: nums.length ? Math.max(...nums) : null,
      number: take('.js-case-header-case_num').map(e => e.innerText.trim())
        .find(n => /^[АA]\d{1,3}[А-ЯA-Z]?\s*[-–—]\s*\d{1,8}\/\d{4}$/i.test(n)) || '',
      status: text(document, '.b-case-header-desc'),
      source: location.href,
      parties: Object.fromEntries(
        ['plaintiffs', 'defendants', 'third', 'others'].map((k) => [
          k,
          take('table.b-case-info td.' + k)
            .map((x) => x.innerText.trim().slice(0, 800))
            .filter(Boolean)
            .slice(0, 45),
        ]),
      ),
      instances: take('.b-chrono-item-header')
        .map((x) => ({ summary: x.innerText.trim().slice(0, 850), documents: links(x) }))
        .slice(0, 35),
      events: take('.js-chrono-item').slice(0, 100).map(event),
    };
  });
  return r;
}

function norm(value) {
  return String(value).trim().toUpperCase().replace(/^A/, 'А').replace(/\s/g, '').replace(/[–—]/g, '-');
}
async function caseAct(a) {
  const q = { case_number: a.case_number, page: 1 };
  const found = await search(q);
  const rows = found.rows.filter((r) => norm(r.label) === q.case_number);
  if (rows.length !== 1) fail('mismatch', 'Нужна одна строка с точным номером дела.');
  const cardLink = new URL(rows[0].href);
  if (
    !permits({ url: cardLink.href, method: 'GET', resourceType: 'mainFrame' }, 'card') ||
    !/^\/card\/[a-f0-9-]{36}$/i.test(cardLink.pathname)
  )
    fail('invalid_card', 'Ссылка не является карточкой КАД.');
  const d = await card(cardLink.href, true, a.page);
  if (
    norm(d.number) !== q.case_number ||
    new URL(d.source).pathname.toLowerCase() !== cardLink.pathname.toLowerCase()
  )
    fail('mismatch', 'Заголовок или ссылка открытой карточки не совпали с найденным делом.');
  if (d.page !== a.page) fail('page_unavailable', 'КАД не открыл нужную страницу.');
  const uid = cardLink.pathname.split('/')[2].toLowerCase();
  const docs = new Map();
  for (const event of d.events)
    for (const doc of event.documents) {
      const key = docIdentity(doc.url);
      if (!key || !key.startsWith(uid + '/'))
        fail('invalid_document', 'Карточка содержит неподтверждённую ссылку на PDF.');
      if (!docs.has(key))
        docs.set(key, { url: doc.url, date: event.date, published: event.published, title: doc.title });
    }
  const item = [...docs.values()][a.act_index - 1];
  if (!item)
    fail('act_unavailable', 'На этой странице нет видимой ссылки с указанным порядковым номером.');
  active = 'pdf';
  selected = docIdentity(item.url);
  const reply = await space.fetch(item.url, {
    method: 'GET',
    redirect: 'follow',
    signal: AbortSignal.timeout(30000),
  });
  if (!selected || docIdentity(reply.url) !== selected)
    fail('invalid_document', 'При переходе изменился документ.');
  if (reply.status === 429) fail('limited', 'КАД ограничил частоту запросов.');
  if ([401, 403].includes(reply.status))
    fail('verification_required', 'КАД требует подтверждение доступа.');
  if (!reply.ok || !reply.body) fail('unconfirmed', 'КАД не вернул содержимое PDF.');
  const max = 25 * 1024 * 1024;
  if (Number(reply.headers.get('content-length')) > max) fail('invalid_pdf', 'Файл больше 25 МиБ.');
  let size = 0;
  const parts = [];
  for await (const block of reply.body) {
    size += block.length;
    if (size > max) fail('invalid_pdf', 'Файл больше 25 МиБ.');
    parts.push(block);
  }
  const data = Buffer.concat(parts);
  if (!data.subarray(0, 1024).toString('utf8').trimStart().startsWith('%PDF-'))
    fail('unconfirmed', 'КАД вернул страницу вместо PDF. Проверьте документ в Chrome.');
  return {
    ok: true,
    number: d.number,
    card: d.source,
    document: item.url,
    source: reply.url,
    act_count: docs.size,
    event_date: item.date,
    published: item.published,
    bytes: data.toString('base64'),
  };
}

async function run(a) {
  space = session.fromPartition('kad-ephemeral', { cache: false });
  space.setPermissionRequestHandler((_c, _p, reply) => reply(false));
  space.setPermissionCheckHandler(() => false);
  space.on('will-download', (e) => e.preventDefault());
  space.webRequest.onBeforeRequest((d, cb) => {
    const ok = permits(d, active, selected);
    cb({ cancel: !ok });
  });
  space.webRequest.onCompleted((d) => {
    if (d.method === 'POST' && d.statusCode === 200 && permits(d, active)) completedSearch = true;
  });
  win = new BrowserWindow({
    show: false,
    width: 1360,
    height: 920,
    webPreferences: {
      nodeIntegration: false,
      contextIsolation: true,
      sandbox: true,
      webSecurity: true,
      session: space,
      backgroundThrottling: false,
      webviewTag: false,
      allowRunningInsecureContent: false,
    },
  });
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  win.webContents.on('will-attach-webview', (e) => e.preventDefault());
  win.webContents.on('will-navigate', (e, u) => {
    if (!permits({ method: 'GET', url: u, resourceType: 'mainFrame' }, active)) e.preventDefault();
  });
  if (a.mode === 'case_act') return caseAct(a);
  if (a.mode === 'card') {
    return card(a.url, a.expand, a.page || 1);
  }
  if (a.mode === 'search') return search(a.filters);
  if (a.mode === 'courts') {
    active = 'home';
    await show(HOME + '/');
    await until(
      async () => await read(() => document.querySelectorAll('#Courts option').length > 4),
      15,
      'КАД не показал список судов.',
    );
    return {
      ok: true,
      courts: await read(() =>
        [...document.querySelectorAll('#Courts option')]
          .filter((e) => e.value && e.text.trim())
          .map((e) => ({ code: e.value, name: e.text.trim() })),
      ),
    };
  }
  fail('invalid_arguments', 'Неизвестная операция.');
}
setTimeout(() => end({ ok: false, code: 'timeout', message: 'Истекло время ожидания КАД.' }), 88000);
app
  .whenReady()
  .then(async () => {
    const raw = fs.readFileSync(0, 'utf8');
    return run(JSON.parse(raw));
  })
  .then(end)
  .catch((e) =>
    end({
      ok: false,
      code: typeof e.code === 'string' && /^[a-z_]+$/.test(e.code) ? e.code : 'browser_error',
      message: /^[а-яА-ЯЁё]/.test(e.message) ? e.message : 'Не удалось обработать страницу КАД.',
    }),
  );
