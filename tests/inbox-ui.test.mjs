/**
 * inbox-ui.test.mjs — волна 36, P1: экран «Входящие» и полоса быстрой записи
 * убраны из интерфейса (Д89). Серверные данные/маршруты не удалены.
 *
 * Проверяем:
 *  1) вкладки «Входящие» нет ни в маршрутах, ни в словаре;
 *  2) старый адрес `#/room/<id>/inbox` перенаправляется на экран комнаты;
 *  3) модуль старого экрана больше не рисует «Входящие», а уводит в комнату;
 *  4) полоса «Быстрая запись» стала невидимой пустышкой и ничего не отправляет.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { installMiniDom, resetMiniDom, tick } from './mini-dom.mjs';

installMiniDom();

const { parseHash, TABS, TAB_IDS } = await import('../web/js/router.js');
const { TAB_TITLES } = await import('../web/js/text-ru.js');
const { mount: mountInbox, roomScreenHash } = await import('../web/js/views/inbox.js');
const { installQuickCapture, captureBadge, captureCount } = await import('../web/js/quick-capture.js');
const { h } = await import('../web/js/util.js');

test('вкладки «Входящие» нет в маршрутах и словаре', () => {
  assert.equal(TAB_IDS.includes('inbox'), false);
  assert.equal(TABS.some((t) => t.id === 'inbox'), false);
  assert.equal(Object.prototype.hasOwnProperty.call(TAB_TITLES, 'inbox'), false);
});

test('старый адрес «Входящие» ведёт на доску задач комнаты', () => {
  const route = parseHash('#/room/cafe/inbox');
  assert.equal(route.redirect, '#/room/cafe/tasks');
  assert.equal(route.view, 'tasks-board');
  assert.equal(route.tab, 'tasks');
  assert.equal(parseHash('#/room/cafe/tasks').redirect, undefined, 'новый адрес не трогаем');
});

test('модуль старого экрана уводит на экран комнаты без «Такой страницы нет»', async () => {
  resetMiniDom();
  const el = h('div');
  const seen = [];
  const inst = await mountInbox(el, { room: { id: 'laundry' }, navigate: (hash) => seen.push(hash) });
  assert.deepEqual(seen, ['#/room/laundry/tasks']);
  assert.equal(roomScreenHash('laundry'), '#/room/laundry/tasks');
  assert.equal(roomScreenHash(''), '#/');
  assert.doesNotMatch(el.textContent, /Входящ/);
  inst.unmount();
});

test('полоса быстрой записи скрыта и ничего не отправляет', async () => {
  resetMiniDom();
  const cap = installQuickCapture({ api: { post: async () => { throw new Error('нельзя'); } } });
  cap.sync({ name: 'room', roomId: 'cafe' });
  assert.ok(cap.bar.hasAttribute('hidden'), 'полоса не видна');
  assert.equal(await cap.submit(), false);
  assert.equal(captureCount('cafe'), 0);
  cap.field.value = 'текст';
  assert.equal(await cap.submit(), false, 'даже с текстом ничего не уходит');
});

test('бейдж старой вкладки скрыт всегда', () => {
  resetMiniDom();
  const badge = captureBadge('cafe');
  assert.ok(badge.hasAttribute('hidden'));
  assert.match(badge.getAttribute('class'), /hidden/);
});
