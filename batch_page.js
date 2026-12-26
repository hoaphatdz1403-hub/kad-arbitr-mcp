// Executed in an isolated WebKit script world. Only ordinary DOM operations.
const wait = ms => new Promise(resolve => setTimeout(resolve,ms));
const fail = (code) => {throw new Error(code)};
function check() {
  const text = document.body?.innerText || '';
  if (document.querySelector('iframe[src*="captcha" i],input[placeholder*="код с картинки" i]') ||
      /капч[ауи]|подтвердите,? что вы|введите (код|символы) с (картинки|изображения)|я не робот|captcha|проверку безопасности/i.test(text))
    fail('verification_required');
  if (/слишком много запросов|превышен.*лимит|доступ ограничен/i.test(text)) fail('limited');
  if (/технические работы|сервис временно недоступен/i.test(text)) fail('site_unavailable');
  // Failed page requests can leave the previous rows intact.
  const alerts = document.querySelectorAll('.b-case-chrono .error,.b-case-chrono .js-error,[role="alert"]');
  if ([...alerts].some(e => e.getClientRects().length && getComputedStyle(e).visibility === 'visible' &&
      /ошибк[аи] (?:при )?(?:загруз|получ|выполн)|не удалось (?:загруз|получ|обнов)|попробуйте (?:снова|позже)/i.test(e.innerText || '')))
    fail('unconfirmed');
  const numbers = [...document.querySelectorAll('.js-case-header-case_num')]
    .filter(e => e.getClientRects().length && getComputedStyle(e).visibility === 'visible')
    .map(e => (e.innerText || '').toUpperCase().replace(/^A/,'А').replace(/\s/g,'').replace(/[–—]/g,'-'));
  if (!numbers.includes(key) || location.href!==card)
    fail('mismatch');
}
async function until(fn,seconds) {
  const end=Date.now()+seconds*1000;
  do { check(); if (await fn())return; await wait(420); } while(Date.now()<end);
  fail('unconfirmed');
}
let lastNav = {};
function observe(fn, arg) {
  check();
  const snapshot=fn(arg);
  if (arg.action==='scan' && !snapshot.pending) {
    const {page,more,max,next,events,numbers}=snapshot;
    lastNav={instance:arg.instance,page,more,max,next,events,numbers};
  }
  return snapshot;
}
try {
  check();
  const result = await collectChronology({read:observe,until,fail,wait});
  check();
  const labels = [...document.querySelectorAll('.b-chrono-item-header')]
    .filter(e => e.getClientRects().length && getComputedStyle(e).visibility === 'visible')
    .map(e => (e.innerText || '').trim().slice(0, 600));
  if (labels.length!==result.instances) fail('unconfirmed');
  return {...result, labels};
} catch(error) {
  return {lastNav,error:String(error.message).match(/^[a-z_]+$/)?error.message:'schema_changed'};
}
