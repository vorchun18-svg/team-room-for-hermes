/**
 * w35-c-spec.test.mjs — строка «Что будет результатом» в блоке ТЗ (Д85).
 *
 * Проверяем:
 *   * отдельная строка в списке пунктов ТЗ: тип + что + файл результата;
 *   * она участвует в «Перед согласованием · осталось N» и ведёт к себе якорем;
 *   * при `spec.result_missing` — подсказка «Не указано, что будет результатом —
 *     отчёт спросит вас»;
 *   * правка и согласование — тот же механизм, что у обычных пунктов.
 *
 * DOM — tests/mini-dom.mjs; сеть подменена, модели не вызываются.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { installMiniDom, resetMiniDom, findAll } from './mini-dom.mjs';

installMiniDom();

const { buildSpecPanel } = await import('../web/js/views/task-spec.js');

const tick = (ms = 60) => new Promise((r) => setTimeout(r, ms));

function elements(root) {
  return findAll(root, '*');
}

function textOf(root) {
  return String((root && root.textContent) || '');
}

function makeApi(spec) {
  const posts = [];
  return {
    posts,
    get: async (url) => (String(url).endsWith('/spec') ? { spec } : {}),
    post: async (url, body) => { posts.push({ url, body }); return {}; },
  };
}

const RESULT_SPEC = {
  state: 'draft',
  version: 2,
  title: 'ТЗ: заказы кофейни и химчистки',
  goal: 'Свести заказы за неделю и посчитать доставку',
  results: ['Список заказов', 'Смета доставки'],
  result: {
    kind: 'document',
    what: 'Смета доставки за неделю по двум маршрутам',
    path: 'C:/data/rooms/cafe/result/smeta.md',
    status: 'proposed',
  },
  items: [{ id: 's1', text: 'Список заказов собран', status: 'open', where: '' }],
  open_items: [],
  can_approve: true,
  block_reason: '',
  final_check: { state: 'none', items: [] },
  history: [],
};

test('W35-C: строка результата в списке пунктов ТЗ — тип, что и файл', async () => {
  resetMiniDom();
  const api = makeApi(RESULT_SPEC);
  const panel = buildSpecPanel({
    detail: { id: 't_w35c_spec', spec: RESULT_SPEC },
    requestId: 't_w35c_spec', api, toast: () => {},
  });
  assert.ok(panel, 'панель ТЗ собрана');
  await tick();

  const text = textOf(panel.top);
  assert.match(text, /Что будет результатом/);
  assert.match(text, /документ/);
  assert.match(text, /Смета доставки за неделю по двум маршрутам/);
  assert.match(text, /smeta\.md/);

  const row = panel.top.querySelector('[data-result-row="1"]');
  assert.ok(row, 'строка результата отрисована');
  assert.equal(row.getAttribute('data-result-missing'), '0');
  assert.equal(row.getAttribute('data-spec-item'), 'result');
  assert.equal(row.parentNode.localName, 'ol', 'строка живёт в списке пунктов');
  assert.ok(row.parentNode.classList.contains('task-spec__item-list'));

  // Волна 36: своего поля у ТЗ больше нет; правка идёт меткой «к этому пункту»
  // и единственным полем «Сообщение по задаче» внизу страницы.
  assert.equal(panel.bottom.querySelector('.task-spec__input'), null, 'поля правки пунктов нет');
  assert.match(textOf(panel.bottom), /Сообщение по задаче/);
  assert.ok(elements(panel.top).some((n) => n.getAttribute && n.getAttribute('data-action') === 'point-anchor'),
    'у пункта есть метка «к этому пункту»');
});

test('W35-C: result_missing — подсказка и строка в «Перед согласованием»', async () => {
  resetMiniDom();
  const spec = {
    ...RESULT_SPEC,
    version: 1,
    result: undefined,
    result_missing: true,
    open_items: [],
  };
  delete spec.result;
  const api = makeApi(spec);
  const panel = buildSpecPanel({
    detail: { id: 't_w35c_missing', spec },
    requestId: 't_w35c_missing', api, toast: () => {},
  });
  await tick();

  const text = textOf(panel.top);
  assert.match(text, /Не указано, что будет результатом — отчёт спросит вас/);
  assert.match(text, /Перед согласованием/);
  assert.match(text, /осталось 1/, 'строка результата входит в счётчик');
  assert.match(text, /Что будет результатом — не указано/, 'пункт в списке открытых');

  const row = panel.top.querySelector('[data-result-row="1"]');
  assert.ok(row, 'строка результата есть даже без значения');
  assert.equal(row.getAttribute('data-result-missing'), '1');
  const count = panel.top.querySelector('[data-open-count]');
  assert.equal(textOf(count), 'осталось 1');
});

test('W35-C: сервер уже прислал результат в open_items — двойного счёта нет', async () => {
  resetMiniDom();
  const spec = {
    ...RESULT_SPEC,
    result: undefined,
    result_missing: true,
    open_items: [{
      id: 'result', kind: 'result', title: 'Что считать результатом',
      anchor: { kind: 'result', id: 'result', title: 'Что будет результатом' },
    }],
  };
  delete spec.result;
  const api = makeApi(spec);
  const panel = buildSpecPanel({
    detail: { id: 't_w35c_double', spec },
    requestId: 't_w35c_double', api, toast: () => {},
  });
  await tick();

  const count = panel.top.querySelector('[data-open-count]');
  assert.equal(textOf(count), 'осталось 1', 'результат посчитан один раз');
  const list = panel.top.querySelector('.task-spec__open-list');
  assert.equal(findAll(list, '.task-spec__open-item').length, 1);
});
