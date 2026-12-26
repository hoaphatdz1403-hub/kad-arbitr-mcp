'use strict';
const HOME = 'https://kad.arbitr.ru';
const originOK = (u) => u.origin === HOME && !u.username && !u.password;
const cardPath = /^\/Card\/(?:[0-9a-f-]{36})\/?$/i;
function docIdentity(url) {
  try {
    const u = new URL(url);
    if (!originOK(u) || u.hash || !/^(?:\?isAddStamp=(?:true|false))?$/i.test(u.search)) return null;
    const m = decodeURIComponent(u.pathname).match(
      /^\/(?:Kad\/PdfDocument|Document\/Pdf)\/([a-f0-9-]{36})\/([a-f0-9-]{36})\/([a-zа-яё0-9][a-zа-яё0-9_()., -]{1,225}\.pdf)$/i,
    );
    if (!m || m[3].includes('..')) return null;
    return (m[1] + '/' + m[2]).toLowerCase();
  } catch {
    return null;
  }
}
function permits(d, active, selected = null) {
  let u;
  try {
    u = new URL(d.url);
  } catch {
    return false;
  }
  if (!originOK(u)) return false;
  const path = u.pathname.toLowerCase();
  if (active === 'pdf')
    return (
      d.method === 'GET' &&
      !!selected &&
      docIdentity(d.url) === selected &&
      ['xhr', 'other'].includes(d.resourceType)
    );
  if (d.method === 'POST')
    return (
      !u.search && d.resourceType === 'xhr' && active === 'search' && path === '/kad/searchinstances'
    );
  if (d.method !== 'GET') return false;
  if (d.resourceType === 'mainFrame') {
    if (path === '/') return !u.search;
    if (active !== 'card') return false;
    if (cardPath.test(path)) return !u.search;
    return (
      path === '/card' &&
      u.searchParams.size === 1 &&
      /^[АA][0-9]{1,3}[А-ЯA-Z]?-[0-9]{1,8}\/[0-9]{4}$/i.test(u.searchParams.get('number') || '')
    );
  }
  if (d.resourceType === 'subFrame' || d.resourceType === 'webSocket') return false;
  if (/^\/(?:content|static|wasm|images|fonts|bundles)\//i.test(path) || path === '/favicon.ico')
    return true;
  if (d.resourceType === 'xhr' && active === 'card')
    return /^\/(?:kad\/(?:instances?|instanceDocuments|instanceDocumentsPage|caseDocuments|caseParticipants|documents|judges|caseJudges|caseActs|caseInfo|chronology|courts)|card\/(?:participants|documents|judges|acts|instances?|caseInfo|chronology)|instance\/(?:documents?|items))\/?$/i.test(
      path,
    );
  return false;
}
module.exports = { HOME, permits, docIdentity };
