'use strict';
// Offline, synthetic DOM. Serialize the reader just as the browser host does.
const { strict: assert } = require('node:assert');
const { runInNewContext } = require('node:vm');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { collectChronology } = require('../chrono.cjs');

class El {
  constructor(tag, className = '', innerText = '', attrs = {}, children = []) {
    Object.assign(this, { tag, className, innerText, attrs, children }, attrs);
    for (const child of children) child.parent = this;
  }
  matches(query) {
    return query.split(/, */).some((s) => {
      if (s.startsWith('.')) return this.className.split(' ').includes(s.slice(1));
      if (s.startsWith('li.')) return this.tag === 'li' && this.matches(s.slice(2));
      if (s === 'a[href*=".pdf" i]') return this.tag === 'a' && /\.pdf/i.test(this.href);
      if (s.startsWith('[')) {
        const [, key, value] = s.match(/^\[([\w-]+)(?:="([^"]*)")?\]$/);
        return key in this.attrs && (!value || this.attrs[key] === value);
      }
      return s === this.tag;
    });
  }
  getClientRects() { return this.hidden ? [] : [{}]; }
  getAttribute(name) { return this.attrs[name] ?? null; }
  closest(query) { return this.matches(query) ? this : this.parent?.closest(query); }
  querySelectorAll(query) {
    return this.children.flatMap((e) => [
      ...(e.matches(query) ? [e] : []), ...e.querySelectorAll(query),
    ]);
  }
}
const pdf = (id) => new El('a', '', 'Тест ' + id, { href: 'https://example.invalid/' + id + '.pdf' });
const row = (id, docs = []) => new El('div', 'js-chrono-item', id, {}, [
  new El('span', 'case-date', '02.03.2024'),
  new El('span', 'b-case-publish_info', '04.03.2024 08:00:00'),
  ...docs.map(pdf),
]);
function instance(pages, options = {}) {
  return { pages, page: 1, open: false, clicks: [], clock: 0, ...options };
}
function render(g) {
  if (g.advanceAt && g.clock >= g.advanceAt) {
    g.page++;
    g.nums = null;
    g.advanceAt = 0;
    g.arrow = false;
  }
  const collapse = new El('a', 'js-collapse', '', {
    title: 'Ознакомиться с полной хронологией',
    ...(g.aria ? { 'aria-expanded': String(g.open) } : {}),
    click() { g.open = true; g.clicks.push('open'); },
  });
  const head = new El('div', 'b-chrono-item-header', 'Инстанция', {}, [
    collapse, ...(g.headers || []).map(pdf),
  ]);
  if (g.preview && (!g.open || g.clock < g.previewUntil)) return [head, g.preview];
  if (!g.open) return [head];
  if (g.busy && g.advanceAt) return [head, row('Загрузка…')];
  let i = g.page;
  if (g.left > 0) { g.left--; i--; }
  const nodes = [head, ...g.pages[i - 1]];
  if (g.pages.length === 1 || g.clock < g.pagerAt || (g.drop && g.page > 1)) return nodes;
  const numbers = (g.page === g.pages.length && g.lastNums) || g.nums || g.pages.map((_, n) => n + 1);
  const items = numbers.map((n) =>
    new El('li', 'js-chrono-pagination-pager-item' +
      (n === g.page && !g.noActive ? ' js-chrono-pagination-pager-item--active' : ''),
    String(n), { click() { g.left = g.delay || 0; g.page = n; g.clicks.push(n); } }));
  if (g.arrow) items.push(new El('li','js-chrono-pagination-pager-item--arrow next','→',{
    click() {
      g.clicks.push('end');
      g.checkedAt = g.clock;
      if (g.arrow === 'back') g.page = 1;
      if (g.forwardDelay) g.advanceAt = g.clock + g.forwardDelay;
    }
  }));
  if (g.trailing) items.push(new El('li', '', g.trailing));
  if (g.disabledNext && g.page === g.pages.length) {
    items.push(new El('li', 'pager--disabled', '›', {}, [new El('a', '', '›')]));
  }
  return [...nodes, new El('ul', 'js-chrono-pagination', '', {}, items)];
}
function fail(code, message) { throw Object.assign(new Error(message), { code }); }
function cardDOM(g) {
  const side = new El('div','js-case-sides_paginator','',{},[
    new El('ul','js-chrono-pagination','',{},[1,2,3,4].map(n => new El('li',
      'js-chrono-pagination-pager-item' + (n === 1 ? ' js-chrono-pagination-pager-item--active' : ''),
      String(n), { click() { throw new Error('participant_pager_clicked'); } }))),
  ]);
  const area = new El('div','b-case-chrono-content','',{},render(g));
  return new El('main','','',{},[side,area]);
}
// Exercise the single-page path without starting Electron or opening a URL.
async function singlePage(g, page) {
  const code = readFileSync(join(__dirname, '..', 'browser.cjs'),'utf8');
  const reader = code.slice(code.indexOf('async function card('),code.indexOf('function norm('));
  return runInNewContext(reader + '\ncard("https://example.invalid/",true,page)', {
    page, fail, goCard:async()=>{}, wait:async()=>{},
    until:async predicate=>assert.ok(await predicate()),
    read(fn,arg) {
      return runInNewContext('(' + fn.toString() + ')(arg)', {
        arg, document:cardDOM(g), location:{href:'https://example.invalid/'},
      });
    },
  });
}
async function check(...groups) {
  const tick = ms => { for (const g of groups) g.clock += ms; };
  const data = await collectChronology({
    read(fn, arg) {
      const document = new El('main', '', '', {}, groups.flatMap(render));
      return runInNewContext('(' + fn.toString() + ')(arg)', {
        arg, document, getComputedStyle() { return { visibility: 'visible' }; },
      });
    },
    async until(predicate, seconds, message) {
      for (let ms = 0; ms < seconds * 1000; ms += 420) {
        if (await predicate()) return;
        tick(420);
      }
      fail('unconfirmed', message);
    },
    async wait(ms) { tick(ms); },
    fail,
  });
  return JSON.parse(JSON.stringify(data));
}
// Exercise the actual browser-side script against an in-memory page. A
// transient error during the final arrow check must invalidate the result.
function batch(g, alertAt = Infinity, numbers = ["305-ЭС26-1","Ф05-1/2026","09АП-9/2026","А77-9/2026"]) {
  const source = name => readFileSync(join(__dirname, '..', name), 'utf8');
  const card = 'https://example.invalid/test';
  const key = 'А77-9/2026';
  const doc = {
    body: { innerText: 'Карточка' },
    querySelector(selector) {
      return selector === '.js-case-header-case_num' ? { innerText:key } : null;
    },
    querySelectorAll(selector) {
      if (selector === '.js-case-header-case_num') return numbers.map(n=>new El('span','js-case-header-case_num',n));
      if (selector.includes('[role="alert"]')) return g.clock >= alertAt ?
        [new El('div','error','Не удалось загрузить хронологию')] : [];
      return cardDOM(g).querySelectorAll(selector);
    },
  };
  return runInNewContext(source('chrono.cjs') + '\n(async () => {\n' + source('batch_page.js') + '\n})()', {
    document:doc, key, card, location:{href:card}, module:{},
    Date:{ now:()=>g.clock },
    setTimeout(cb, ms) { g.clock += ms; cb(); },
    getComputedStyle() { return {visibility:'visible'}; },
  });
}
(async () => {
  const a = instance([[row('1'), row('2', ['a', 'b'])], [row('1'), row('3', ['c'])],
    [row('4')]], { headers: ['b'], delay: 2 });
  const b = instance([[row('5', ['d'])]]);
  const c = instance([[row('6', ['e'])], [row('7', ['f'])]], { open: true, disabledNext: true });
  const d = await check(a, b, c);
  assert.equal(d.instances, 3);
  assert.deepEqual(d.pages.map((p) => [p.instance, p.page, p.events, p.links.length]),
    [[1,1,2,2], [1,2,2,1], [1,3,1,0], [2,1,1,1], [3,1,1,1], [3,2,1,1]]);
  assert.deepEqual(d.pages[0].links[0], {
    url: pdf('a').href, title: 'Тест a', date: '02.03.2024', published: '04.03.2024 08:00:00', row: 2,
  });
  assert.deepEqual(d.headers, [{ url: pdf('b').href, title: 'Тест b', instance: 1 }]);
  assert.deepEqual(a.clicks, ['open', 2, 3]);
  assert.deepEqual(b.clicks, ['open']);
  assert.deepEqual(c.clicks, [2]);
  const two = [[row('1')], [row('2')]];
  const card = await singlePage(instance(two,{open:true}),2);
  assert.equal(card.page,2);
  assert.equal(card.last_page,2);
  const onlySidePager = await singlePage(instance([[row('1')]],{open:true}),1);
  assert.equal(onlySidePager.last_page,null);
  await assert.rejects(singlePage(instance(two,{open:true}),3), {code:'page_unavailable'});
  const terminal=instance(two,{arrow:true});
  assert.equal((await check(terminal)).pages.length,2);
  assert.deepEqual(terminal.clicks,['open',2,'end']);
  assert.equal(terminal.clock - terminal.checkedAt, 10000);
  const three = [...two, [row('3',['last'])]];
  for (const aria of [true, false]) {
    const preview = instance(three, { aria, preview:row('Кратко',['preview']), previewUntil:2800 });
    assert.deepEqual((await check(preview)).pages.map(p=>p.page),[1,2,3]);
    assert.deepEqual(preview.clicks, ['open',2,3]);
  }
  const single = instance([[row('1')]], { open:true, aria:true });
  assert.equal((await check(single)).pages.length, 1);
  assert.deepEqual(single.clicks, []);
  await assert.rejects(check(instance(two, { preview:row('Кратко'), previewUntil:Infinity })), { code:'unconfirmed' });
  assert.equal((await check(instance(three, { pagerAt:2000 }))).pages.length,3);
  const full = Array.from({length:30}, (_, i) => row('Строка '+i));
  assert.equal((await check(instance([full, [row('last')]], { pagerAt:6000 }))).pages.length,2);
  await assert.rejects(check(instance([full])), { code:'unconfirmed' });
  await assert.rejects(check(instance([[row('1')],full],{arrow:true})), { code:'unconfirmed' });
  for (const [forwardDelay,busy] of [[6200,false],[17200,true]]) {
    const delayed = instance(three, { nums:[1,2], arrow:true, forwardDelay, busy });
    const got = await check(delayed);
    assert.equal(got.pages.length,3);
    assert.equal(got.pages[2].links[0].title,'Тест last');
    assert.deepEqual(delayed.clicks,['open',2,'end']);
  }
  const stalled = instance(three, { nums:[1,2], arrow:true, forwardDelay:23500, busy:true });
  await assert.rejects(check(stalled), {code:'unconfirmed'});
  assert.equal(stalled.clock - stalled.checkedAt, 22000);
  await assert.rejects(check(instance(three,{lastNums:[2,3], arrow:true})), {code:'unconfirmed'});
  const many = Array.from({length:18}, (_,p) => full.map((_,i) => row('Событие '+p+' / '+i)));
  const suffix = {lastNums:[1,2,13,14,15,16,17,18], arrow:true};
  await assert.rejects(check(instance(many,suffix)), {code:'unconfirmed'});
  many.at(-1)[29] = row('Заявление о признании должника банкротом');
  const long = instance(many,suffix);
  const all = await batch(long);
  assert.equal(all.pages.length,18);
  assert.equal(all.pages.reduce((n,p)=>n+p.events,0),540);
  assert.deepEqual([...all.pages.at(-1).numbers],suffix.lastNums);
  assert.equal(all.pages.at(-1).entries[29], 'Заявление о признании должника банкротом');
  assert.deepEqual({...all.pages.at(-1).end},
    {witnessed:17, abbreviated:true, petition:true, stable:true, visited:18});
  assert.ok(long.clock - long.checkedAt >= 21000);
  assert.equal((await batch(instance(many,suffix),long.checkedAt+15400)).error,'unconfirmed');
  await assert.rejects(check(instance(many,{arrow:true,lastNums:[1,2,13,15,16,17,18]})),
    {code:'unconfirmed'});
  const truncated = [...many.slice(0,-1), [row('A'.repeat(900))]];
  const shortEnd = await check(instance(truncated,suffix));
  assert.equal(shortEnd.pages.at(-1).entries[0].length,850);
  assert.equal(shortEnd.pages.at(-1).end.stable,true);
  const sample = [full,full.map((_,i)=>row('Другая '+i)),full.slice(0,16)];
  assert.equal((await batch(instance(sample,{arrow:true}))).pages.length,3);
  assert.equal((await batch(instance(sample,{arrow:true}),Infinity,['Ф05-1/2026','А77-90/2026'])).error,'mismatch');
  assert.equal((await batch(instance(sample,{arrow:true}),Infinity,['A77-9/2026'])).labels.length,1);
  assert.equal((await batch(instance(sample,{arrow:true}), 5600)).error,'unconfirmed');
  await assert.rejects(check(instance(two,{arrow:'back'})),{code:'page_unavailable'});
  await assert.rejects(check(), { code: 'unconfirmed' });
  await assert.rejects(check(instance([[]])), { code: 'unconfirmed' });
  await assert.rejects(check(instance([[row('Загрузка…')]])), { code: 'unconfirmed' });
  await assert.rejects(check(instance(two, { noActive: true })), { code: 'unconfirmed' });
  await assert.rejects(check(instance(two, { nums: [1,3] })), { code: 'page_unavailable' });
  await assert.rejects(check(instance(two, { trailing: '...' })), { code: 'page_unavailable' });
  await assert.rejects(check(instance(two, { drop: true })), { code: 'unconfirmed' });
  await assert.rejects(check(instance([...two, [row('1')]])), { code: 'unconfirmed' });
  console.log(JSON.stringify({ok:true, offline:true, instances:d.instances, pages:d.pages.length}));
})().catch((error) => { console.error(error); process.exitCode = 1; });
