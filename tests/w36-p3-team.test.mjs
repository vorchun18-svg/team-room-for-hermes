/**
 * w36-p3-team.test.mjs — K3 волны 36 (Д90): «Команда → возможности», только чтение.
 *
 * Нейтральные фикстуры (кафе / химчистка / перевозки). Проверяем:
 *   * по каждому участнику — включены/выключены субагенты, модель, лимит, причина;
 *   * подпись «Настраивается в профиле Hermes, здесь только показано»;
 *   * НИ ОДНОЙ кнопки изменения;
 *   * старый сервер / ошибка — блока нет, экран комнаты не ломается.
 *
 * DOM — tests/mini-dom.mjs; сети и моделей нет.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { installMiniDom, resetMiniDom, findAll, textOf } from './mini-dom.mjs';

installMiniDom();

const T = await import('../web/js/views/w36-team-capabilities.js');

const DATA = {
  members: [
    {
      profile: 'cafe-lead', label: 'Руководитель смены кафе',
      subagents: { enabled: true, model: 'deepseek-v4.1-flash', provider: 'ollama-cloud', limit: 10, reason: '' },
    },
    {
      profile: 'laundry-courier', label: 'Курьер химчистки',
      subagents: {
        enabled: false, model: '', provider: '', limit: 0,
        reason: 'нет набора инструментов delegation; лимит 0',
      },
    },
    {
      profile: 'freight-dispatch', label: 'Диспетчер перевозок',
      subagents: { enabled: false, model: '', provider: '', limit: null, reason: 'нет набора инструментов delegation' },
    },
  ],
};

test('K3: возможности участников — состояние, модель, лимит, причина', () => {
  const model = T.capabilitiesModel(DATA);
  assert.equal(model.length, 3);
  assert.equal(model[0].profile, 'cafe-lead', 'включённые — выше');
  assert.equal(model[0].enabled, true);
  assert.equal(model[0].model, 'deepseek-v4.1-flash');
  assert.equal(model[0].limit, 10);
  const courier = model.find((m) => m.profile === 'laundry-courier');
  assert.equal(courier.enabled, false);
  assert.equal(courier.limit, 0);
  assert.match(courier.reason, /лимит 0/);
});

test('K3: блок — подпись «только показано», без кнопок изменения', () => {
  resetMiniDom();
  const block = T.capabilitiesBlock(DATA);
  assert.ok(block);
  const text = textOf(block);
  assert.match(text, /Возможности участников/);
  assert.match(text, /Настраивается в профиле Hermes, здесь только показано\./);
  assert.match(text, /субагенты включены/);
  assert.match(text, /субагенты выключены/);
  assert.match(text, /deepseek-v4\.1-flash/);
  assert.match(text, /10 одновременно/);
  assert.match(text, /0 — запуск запрещён/);
  assert.match(text, /нет набора инструментов delegation; лимит 0/);
  assert.equal(findAll(block, 'button').length, 0, 'ни одной кнопки изменения');
  assert.equal(findAll(block, 'input').length, 0);
  assert.equal(findAll(block, 'select').length, 0);
  const rows = findAll(block, '[data-profile]');
  assert.equal(rows.length, 3);
  assert.equal(rows[0].getAttribute('data-profile'), 'cafe-lead');
});

test('K3: пустые/старые данные — блока нет, страница не падает', () => {
  assert.equal(T.capabilitiesBlock(null), null);
  assert.equal(T.capabilitiesBlock({}), null);
  assert.equal(T.capabilitiesBlock({ members: [] }), null);
  assert.deepEqual(T.capabilitiesModel({ members: [{}, { profile: '' }] }), []);
});

test('K3: загрузка блока — адрес с комнатой, ошибка не ломает экран', async () => {
  resetMiniDom();
  const asked = [];
  const host = globalThis.document.createElement('div');
  const block = await T.mountTeamCapabilities(host, {
    api: { get: async (url) => { asked.push(url); return DATA; } },
    roomId: 'freight',
  });
  assert.ok(block);
  assert.equal(asked[0], '/api/team/capabilities?room=freight');
  assert.match(textOf(host), /Возможности участников/);

  const host2 = globalThis.document.createElement('div');
  host2.appendChild(globalThis.document.createElement('span'));
  const none = await T.mountTeamCapabilities(host2, {
    api: { get: async () => { throw new Error('нет такого маршрута'); } },
    roomId: 'laundry',
  });
  assert.equal(none, null);
  assert.equal(textOf(host2), '', 'ошибка не показывается человеку');
});
