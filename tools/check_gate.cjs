'use strict';
const { strict: assert } = require('node:assert');
const { HOME, permits } = require('../gate.cjs');
let count = 0;
function check(path, method, resourceType, mode, expected) {
  const url = path.startsWith('/') ? HOME + path : path;
  assert.equal(permits({ url, method, resourceType }, mode), expected, method + ' ' + path);
  count++;
}
const id = '11111111-1111-4111-8111-111111111111';
check('/', 'GET', 'mainFrame', 'home', true);
check('/Card/' + id, 'GET', 'mainFrame', 'card', true);
check('/Card?number=' + encodeURIComponent('А40-1/2024'), 'GET', 'mainFrame', 'card', true);
check('/Content/Static/main.css', 'GET', 'stylesheet', 'search', true);
check('/Kad/SearchInstances', 'POST', 'xhr', 'search', true);
check('/Kad/InstanceDocumentsPage?page=2', 'GET', 'xhr', 'card', true);
check('/Kad/InstanceDocumentsPage', 'POST', 'xhr', 'card', false);
check('/Kad/InstanceDocumentsPage', 'GET', 'xhr', 'search', false);
check('/Kad/InstanceDocumentsPage', 'GET', 'mainFrame', 'card', false);
check('/Kad/SearchInstances', 'POST', 'xhr', 'card', false);
check('/Kad/SearchInstances', 'POST', 'mainFrame', 'search', false);
check('/Kad/SearchInstances?other=1', 'POST', 'xhr', 'search', false);
for (const mode of ['card', 'search', 'home']) {
  for (const method of ['POST', 'PATCH', 'PUT', 'DELETE', 'GET']) {
    for (const path of [
      '/login',
      '/subscribe',
      '/send',
      '/edit',
      '/upload',
      '/PrintCard/' + id,
      'https://example.org/',
      'http://kad.arbitr.ru/',
      'file:///etc/hosts',
    ]) {
      check(path, method, 'xhr', mode, false);
    }
  }
  check('/Card/' + id + '?x=1', 'GET', 'mainFrame', mode, false);
  check('https://kad.arbitr.ru.example.org/', 'GET', 'mainFrame', mode, false);
  check('/', 'GET', 'subFrame', mode, false);
  check('/Card?number=anything', 'GET', 'mainFrame', mode, false);
  check('/Content/Static/test', 'GET', 'webSocket', mode, false);
}
const doc = '22222222-2222-4222-8222-222222222222';
const pdf = HOME + '/Kad/PdfDocument/' + id + '/' + doc + '/Test.pdf';
const valid = pdf.replace('/Kad/PdfDocument/', '/Document/Pdf/') + '?isAddStamp=True';
for (const [url, good] of [
  [pdf, true],
  [valid, true],
  [valid.replace(doc, id), false],
  [pdf.replace(id, doc), false],
  [pdf.replace('kad.arbitr.ru', 'example.org'), false],
  [pdf + '?post=true', false],
  [HOME + '/', false],
]) {
  for (const method of ['GET', 'POST']) {
    assert.equal(
      permits({ url, method, resourceType: 'other' }, 'pdf', id + '/' + doc),
      good && method === 'GET',
    );
    count++;
  }
}
console.log(JSON.stringify({ ok: true, offline: true, checks: count }));
