// Д84 (волна 35): внутренние якоря интерактивного отчёта не меняют адрес.
//
// Приложение живёт на хэш-маршрутах (#/room/<комната>/request/<id>). Раньше
// пункт содержания был обычной ссылкой href="#rb-sec-0": клик подменял адрес,
// роутер видел «rb-sec-0» вместо комнаты и показывал «Такой страницы нет».
// Теперь обработчик отчёта отменяет переход, прокручивает к секции и ставит
// на неё фокус. Здесь это проверяется для КАЖДОГО пункта содержания, для
// ссылок блока links, для #id из Markdown и для клавиши Enter.
//
// Запуск: node --test tests/w35-d84-report-anchors.test.mjs

import test from 'node:test';
import assert from 'node:assert/strict';

import { installMiniDom, DOC, MiniEl } from './mini-dom.mjs';
import { installHtmlDom, HtmlElement } from './report-dom.mjs';

installMiniDom();
globalThis.Node = MiniEl;
globalThis.location = { hash: '#/room/cafe/request/r1' };

const { renderReport } = await import('../web/js/report/index.js');

/** Клик по ссылке так, как его увидит обработчик отчёта (root слушает click). */
function fire(report, type, target, extra = {}) {
  const ev = { target, ...extra };
  ev.preventDefault = () => { ev.defaultPrevented = true; ev.prevented = (ev.prevented || 0) + 1; };
  report.dispatch(type, ev);
  return ev;
}

const SPEC = {
  title: 'Отчёт по задаче',
  blocks: [
    { type: 'heading', level: 2, text: 'Первый раздел' },
    {
      type: 'links',
      items: [
        { title: 'Ко второму разделу', url: '#rb-sec-1' },
        { title: 'Файл результата', path: 'C:/docs/result.md' },
        { title: 'Снаружи', url: 'https://example.com/report' },
        { title: 'К задаче', url: '#/room/cafe/request/r1' },
      ],
    },
    { type: 'heading', level: 2, text: 'Второй раздел' },
    { type: 'heading', level: 1, text: 'Третий раздел' },
  ],
};

function mount(spec = SPEC) {
  const host = DOC.createElement('div');
  DOC.body.appendChild(host);
  renderReport(host, spec);
  const report = host.querySelector('.report');
  assert.ok(report, 'отчёт отрисован');
  return { host, report };
}

test('каждый пункт содержания: адрес не меняется, секция прокручена и в фокусе', () => {
  const { report } = mount();
  const toc = report.querySelector('.report__toc');
  const links = toc.querySelectorAll('a');
  assert.equal(links.length, 3, 'в содержании три пункта (два верхних уровня и один заголовок 1-го)');

  links.forEach((link, i) => {
    const id = 'rb-sec-' + i;
    const section = report.querySelector('#' + id);
    assert.ok(section, 'секция ' + id + ' есть в отчёте');
    assert.equal(link.getAttribute('href'), '#' + id, 'пункт ведёт на свою секцию');

    const before = globalThis.location.hash;
    const ev = fire(report, 'click', link);
    assert.equal(ev.prevented, 1, 'переход по якорю отменён (preventDefault)');
    assert.equal(globalThis.location.hash, before, 'адрес приложения не изменился');
    assert.equal(section.scrolledIntoView, true, 'целевая секция получила прокрутку');
    assert.equal(DOC.activeElement, section, 'фокус перешёл на секцию');
  });
});

test('Enter на пункте содержания: тот же переход без смены адреса', () => {
  const { report } = mount();
  const links = report.querySelector('.report__toc').querySelectorAll('a');
  const section = report.querySelector('#rb-sec-1');
  const before = globalThis.location.hash;
  const ev = fire(report, 'keydown', links[1], { key: 'Enter' });
  assert.equal(ev.prevented, 1, 'Enter отменяет нативный переход');
  assert.equal(globalThis.location.hash, before, 'адрес не изменился');
  assert.equal(section.scrolledIntoView, true, 'секция прокручена с клавиатуры');
});

test('блок links: внутренний #якорь прокручивает, файловая ссылка адрес не трогает', () => {
  const { report } = mount();
  const items = report.querySelectorAll('.rb-links__a');
  assert.equal(items.length, 4);

  const inner = items[0];
  assert.equal(inner.getAttribute('href'), '#rb-sec-1');
  const before = globalThis.location.hash;
  const evInner = fire(report, 'click', inner);
  assert.equal(evInner.prevented, 1);
  assert.equal(globalThis.location.hash, before);
  assert.equal(report.querySelector('#rb-sec-1').scrolledIntoView, true);

  // Файловая ссылка (data-path) остаётся href="#": адрес не меняем.
  const file = items[1];
  assert.equal(file.getAttribute('href'), '#');
  const evFile = fire(report, 'click', file);
  assert.equal(evFile.prevented, 1, 'служебная ссылка тоже не меняет адрес');
  assert.equal(globalThis.location.hash, before);

  // Внешняя ссылка ведёт себя как раньше — не перехватываем.
  const outer = items[2];
  const evOuter = fire(report, 'click', outer);
  assert.equal(evOuter.prevented, undefined);
  assert.equal(globalThis.location.hash, before);

  // Маршрут приложения (#/room/...) — не якорь: пусть работает роутер.
  const route = items[3];
  assert.equal(route.getAttribute('href'), '#/room/cafe/request/r1');
  const evRoute = fire(report, 'click', route);
  assert.equal(evRoute.prevented, undefined);
  assert.equal(globalThis.location.hash, before);
});

test('#id из Markdown ([текст](#rb-sec-1)) — тоже без смены адреса', () => {
  // Markdown вставляется единственным разрешённым путём innerHTML, поэтому
  // здесь DOM отчёта (report-dom), а не мини-DOM.
  installHtmlDom();
  globalThis.Node = HtmlElement;
  if (typeof HtmlElement.prototype.scrollIntoView !== 'function') {
    HtmlElement.prototype.scrollIntoView = function scrollIntoView() {
      this.scrolledIntoView = true;
    };
  }
  const host = document.createElement('div');
  renderReport(host, {
    title: 'Отчёт',
    blocks: [
      { type: 'heading', level: 2, text: 'Первый раздел' },
      { type: 'text', md: 'Смотри [второй раздел](#rb-sec-1) и [третий](#rb-sec-2).' },
      { type: 'heading', level: 2, text: 'Второй раздел' },
      { type: 'heading', level: 2, text: 'Третий раздел' },
    ],
  });
  const report = host.querySelector('.report');
  const md = report.querySelector('.rb-text');
  const anchors = md.querySelectorAll('a');
  assert.equal(anchors.length, 2, 'обе ссылки Markdown отрисованы');
  const before = globalThis.location.hash;
  for (const a of anchors) {
    const id = a.getAttribute('href').slice(1);
    const section = report.querySelector('#' + id);
    assert.ok(section, 'секция ' + id + ' есть');
    const ev = fire(report, 'click', a);
    assert.equal(ev.prevented, 1, 'переход по якорю Markdown отменён');
    assert.equal(globalThis.location.hash, before, 'адрес не изменился');
    assert.equal(section.scrolledIntoView, true, 'секция прокручена');
    assert.equal(section._focused, true, 'фокус на секции');
  }
});
