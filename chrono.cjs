'use strict';

// Serialized by browser.cjs. Never pass DOM objects or page-supplied code to the caller.
function chronologyDOM({ instance = 0, action = 'scan', from = 0, count = 0 }) {
  const visible = (e) => e.getClientRects().length && getComputedStyle(e).visibility === 'visible';
  const take = (e, selector) => [...e.querySelectorAll(selector)].filter(visible);
  const text = (e) => (e?.innerText || '').trim();
  const links = (e) => take(e, 'a[href*=".pdf" i]').map((a) => ({
    url: a.href, title: (text(a) || a.title || '').slice(0, 900),
  }));
  // Accordions can leave previous instances open. Scope every row and pager to
  // its own header in document order, even when their containers are siblings.
  const header = '.b-chrono-item-header';
  const groups = [];
  // Participants have their own pager with exactly the same pagination
  // classes, sometimes *before* the first court. Never click it.
  const roots = take(document, '.b-case-chrono-content');
  const scope = roots.length === 1 ? roots[0] : document;
  for (const el of take(scope, header + ', .js-chrono-item, .js-chrono-pagination')) {
    if (el.closest('.js-case-sides_paginator')) continue;
    if (el.matches(header)) {
      groups.push({ head: el, rows: [], pagers: [] });
    } else if (!el.closest(header)) {
      const group = groups.at(-1);
      if (!group) return { bad: true };
      if (el.matches('.js-chrono-item')) group.rows.push(el);
      else group.pagers.push(el);
    }
  }
  if (!instance) return {
    instances: groups.length,
    headers: groups.flatMap(({ head }, i) =>
      links(head).map((link) => ({ ...link, instance: i + 1 }))),
  };
  if (groups.length !== count || !groups[instance - 1]) return { bad: true };
  const { head, rows, pagers } = groups[instance - 1];
  const toggle = take(head, '.js-collapse').find(
    (e) => /полн\S* хронологи/i.test(e.title || '') || e.getAttribute('aria-expanded') === 'false',
  );
  const expanded = toggle?.getAttribute('aria-expanded');
  const rowKey = (row, documents) => [text(row), documents.map((x) => x.url)];
  if (action === 'open') {
    // A collapsed instance can show a preview. Never accept it as a full page.
    if (toggle && expanded !== 'true' && (expanded === 'false' || !rows.length || !pagers.length)) {
      const preview = rows.length ? JSON.stringify(rows.map((r) => rowKey(r, links(r)))) : null;
      toggle.click();
      return { opened: true, preview };
    }
    return { opened: !!rows.length };
  }
  if (expanded === 'false' || head.closest('[aria-busy="true"]') ||
      pagers.some((p) => p.closest('[aria-busy="true"]'))) return { pending: true };
  const disabled = (e) => e.matches('[disabled], [aria-disabled="true"]') ||
    /(?:^|[\s_-])disabled(?:\s|$)/i.test(e.className);
  const enabled = (e) => !disabled(e) && !disabled(e.closest('li') || e);
  const number = (e) => /^[1-9]\d*$/.test(text(e)) ? Number(text(e)) : 0;
  const nav = pagers.map((pager) => {
    const current = take(pager, '.js-chrono-pagination-pager-item--active, [aria-current="page"]');
    const indices = new Set(current.map(number));
    const active = indices.size === 1 ? number(current[0]) : 0;
    const items = take(pager, 'li');
    const nums = items.map(number);
    const next = items.find((e) => number(e) === active + 1 && enabled(e));
    // A cut-off group of page numbers must never look like the end.
    // KAD renders the same right arrow even at the end of the numbered list.
    const terminalArrow = items.find(e => enabled(e) && e.matches('.js-chrono-pagination-pager-item--arrow') &&
      /(?:^|\s)next(?:\s|$)/.test(e.className) && text(e)==='→');
    const more = take(pager, 'li, a, button').some((e) => enabled(e) && e!==terminalArrow &&
      (!terminalArrow || e.closest('li')!==terminalArrow) &&
      (/^(?:›|»|→|>|>>)$/.test(text(e)) ||
       /следующ|далее|\bnext\b/i.test([text(e), e.title, e.getAttribute('aria-label')].join(' '))));
    const trailing = items.slice(items.findLastIndex((e) => number(e) > 0) + 1)
      .some((e) => /…|\.\.\./.test(text(e)));
    const numbers = nums.filter(Boolean);
    return { active, max: Math.max(0, ...numbers), numbers, more: more || trailing, next, terminalArrow };
  });
  const { active, max, more, next, numbers } = nav[0] || { active: 1, max: 1, more: false, numbers: [] };
  if (!active || !max || nav.some((p) =>
    p.active !== active || p.max !== max || p.more !== more || !!p.next !== !!next ||
    p.numbers.join(',') !== numbers.join(',') || !!p.terminalArrow !== !!nav[0].terminalArrow)) {
    return { pending: true };
  }
  if (action === 'verifyEnd') {
    const arrow=nav[0]?.terminalArrow;
    if (!arrow || from!==active || max!==active || more || next) return {checked:false};
    arrow.click();
    return {checked:true};
  }
  if (action === 'advance') {
    if (!next || from !== active || !rows.length) return { moved: false };
    next.click();
    return { moved: true };
  }
  if (!rows.length || rows.some((r) =>
    !text(r) || r.closest('[aria-busy="true"]') || /^(?:ид[её]т )?загрузка[. …]*$/i.test(text(r))))
    return { pending: true };
  const result = [];
  const signature = [];
  for (const [index, row] of rows.entries()) {
    const date = text(take(row, '.case-date')[0]);
    const published = text(take(row, '.b-case-publish_info')[0]).slice(0, 300);
    const documents = links(row);
    for (const doc of documents) result.push({ ...doc, date, published, row: index + 1 });
    signature.push(rowKey(row, documents));
  }
  return {
    instance, page: active, max, more, numbers, next: !!next, verifyEnd: !!nav[0]?.terminalArrow,
    events: rows.length, links: result,
    entries: signature.map(([value]) => value.slice(0, 850).replace(/[\uD800-\uDBFF]$/, '')),
    signature: JSON.stringify(signature),
  };
}

async function collectChronology({ read, until, fail, wait }) {
  // KAD currently returns 30 events per full chronology page. A full block
  // without a pager, or with only a non-responsive arrow, is ambiguous.
  const fullBatch = 30;
  const changed = () => fail('unconfirmed', 'Не удалось сопоставить хронологию с инстанциями КАД.');
  const inventory = () => read(chronologyDOM, {});
  let start;
  await until(async () => {
    start = await inventory();
    return start.instances > 0;
  }, 20, 'КАД не показал инстанции дела.');
  const { instances, headers } = start;
  const pages = [];
  for (let instance = 1; instance <= instances; instance++) {
    const scan = (action, from = 0) =>
      read(chronologyDOM, { count: instances, instance, action, from });
    const opened = await scan('open');
    if (opened.bad) changed();
    const seen = new Set();
    let highest = 1, witnessed = 0;
    for (let page = 1; ; page++) {
      if (page > 1000)
        fail('page_unavailable', 'Превышен предел обхода страниц КАД. Выгрузка не завершена.');
      let previous, snapshot;
      // The selected page can change before the AJAX response replaces old
      // events. Require two consistent reads and a previously unseen body.
      await until(async () => {
        const s = await scan('scan');
        if (s.bad) changed();
        if (s.pending || s.page !== page || seen.has(s.signature) ||
            (page === 1 && opened.preview === s.signature) ||
            (!s.numbers.length && s.events >= fullBatch)) {
          previous = null;
          return false;
        }
        const stamp = JSON.stringify(s);
        if (stamp !== previous) {
          previous = stamp;
          // Rows may be rendered well before the pager is inserted.
          if (!s.numbers.length) await wait(2400);
          return false;
        }
        snapshot = s;
        return true;
      }, 22, 'КАД не подтвердил загрузку страницы ' + page + ' инстанции ' + instance + '.');
      const { events, links, signature, max, more, next, numbers, entries } = snapshot;
      seen.add(signature);
      if (max > highest) {
        highest = max;
        witnessed = 0;
      }
      // Count distinct confirmed earlier pages showing the same final pair.
      if (page < max && max === highest && numbers.includes(max - 1)) witnessed++;
      const record = { instance, page, events, links, entries, numbers };
      pages.push(record);
      if (!next) {
        if (page !== highest || more)
          fail('page_unavailable', 'Нет перехода к следующей странице хронологии КАД.');
        const contiguous = numbers.length === page && numbers.every((n, i) => n === i + 1);
        // Long lists display 1, 2, …, N-k, …, N. An internal gap in the
        // display is only acceptable after we actually visited every page.
        const abbreviated = numbers.length >= 5 && numbers[0] === 1 && numbers[1] === 2 &&
          numbers[2] > 3 && numbers.at(-1) === page &&
          numbers.slice(2).every((n, i) => n === page - numbers.length + i + 3) &&
          witnessed >= 2 && seen.size === page;
        const petition = /заявлени[ея]\s+о\s+признании\s+должника\s+(?:несостоятельным|банкротом)/i
          .test(entries.at(-1));
        let stable = false;
        if (snapshot.verifyEnd) {
          if (!(await scan('verifyEnd', page)).checked) changed();
          // For a full last block require both the repeatedly witnessed
          // bound and the original bankruptcy petition. Never accept a busy
          // or changing page as an inert arrow.
          const fullEnd = events === fullBatch && petition && witnessed >= 2;
          const settle = events < fullBatch ? 10000 : fullEnd ? 21000 : Infinity;
          let arrived = false, busy = false;
          const started = Date.now();
          for (let tick = 1; tick <= 55; tick++) {
            await wait(400);
            const after = await scan('scan');
            if (after.bad) changed();
            if (after.pending) busy = true;
            else if (after.page === page + 1) {
              arrived = true;
              break;
            } else if (after.page !== page) {
              fail('page_unavailable', 'Стрелка открыла другую страницу хронологии.');
            } else if (JSON.stringify(after) !== previous) busy = true;
            const elapsed = Date.now() - started;
            if (!busy && (contiguous || abbreviated) && Math.max(tick * 400, elapsed) >= settle) {
              stable = true;
              break;
            }
            if (elapsed >= 22000) break;
          }
          if (arrived) continue;
          if (!stable) fail('unconfirmed', 'Не подтверждена последняя страница КАД.');
        }
        if (numbers.length && !contiguous && !abbreviated) changed();
        record.end = { witnessed, abbreviated, petition, stable, visited: seen.size };
        break;
      }
      await wait(400);
      if (!(await scan('advance', page)).moved)
        fail('page_unavailable', 'Перед переходом изменилась навигация по делу.');
    }
  }
  const end = await inventory();
  if (end.instances !== instances || JSON.stringify(end.headers) !== JSON.stringify(headers)) changed();
  return { pages, headers, instances };
}

module.exports = { collectChronology };
