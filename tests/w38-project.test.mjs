/**
 * w38-project.test.mjs — волна 38 (Д100, Д106, Д117): экран «Проект целиком».
 *
 * Проверяет:
 *   • маршрут #/room/<room>/project/<root> разбирается роутером;
 *   • на экране: статус «В работе» и причина, этап, доля готовности,
 *     «Руководитель: разбил на N подзадач, собрано M», дерево подзадач
 *     (статус, исполнитель, результат, блокировка и кто снимает, ссылка),
 *     «Что ждёт вас», «Что сделано» из execution;
 *   • строка «разбил на N…» и блок исполнения для свода/карточки задачи;
 *   • экран открывается из задачи и с доски (ссылки).
 *
 *   node --test tests/w38-project.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { installFakeDom, uninstallFakeDom, FakeElement } from './fake-dom.mjs';
import { parseHash } from '../web/js/router.js';
import {
  renderProjectView, projectHref, taskLink, buildLeadSummaryBlock, buildExecutionBlock, mount,
} from '../web/js/views/project.js';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const FIXTURE = JSON.parse(readFileSync(join(ROOT, 'fixtures', 'w38_project.json'), 'utf8'));

function patchDom() {
  const P = FakeElement.prototype;
  if (typeof P.append !== 'function') {
    P.append = function append(...nodes) {
      for (const n of nodes) if (n && typeof n.nodeType === 'number') this.appendChild(n);
    };
  }
  if (typeof P.remove !== 'function') {
    P.remove = function remove() {
      if (this.parentNode && typeof this.parentNode.removeChild === 'function') this.parentNode.removeChild(this);
      else this.parentNode = null;
    };
  }
}

function findAll(root, pred) {
  const out = [];
  const walk = (n) => {
    if (!n || typeof n !== 'object') return;
    if (n.nodeType === 1 && pred(n)) out.push(n);
    for (const c of n.childNodes || []) walk(c);
  };
  walk(root);
  return out;
}
const byClass = (root, cls) => findAll(root, (n) => String(n.getAttribute && n.getAttribute('class') || '').split(/\s+/).includes(cls));
const byAttr = (root, name, value) => findAll(root, (n) => Boolean(n.getAttribute)
  && n.getAttribute(name) !== null && (value === undefined || n.getAttribute(name) === value));
function textOf(node) {
  if (!node) return '';
  if (node.nodeType === 3) return String(node.data || '');
  return (node.childNodes || []).map(textOf).join('');
}

test('маршрут «Проект целиком»: #/room/cafe/project/<root>', () => {
  const r = parseHash('#/room/cafe/project/t_b38a0001');
  assert.equal(r.name, 'project');
  assert.equal(r.view, 'project');
  assert.equal(r.roomId, 'cafe');
  assert.equal(r.id, 't_b38a0001');
  assert.equal(projectHref('cafe', 't_b38a0001'), '#/room/cafe/project/t_b38a0001');
  assert.equal(taskLink('cafe', 't_b38a0002'), '#/room/cafe/request/t_b38a0002');
});

test('экран проекта: статус, причина, этап, доля, «разбил на N», дерево и ожидания', () => {
  installFakeDom();
  patchDom();
  try {
    const node = renderProjectView(FIXTURE, { roomId: 'cafe', requestId: FIXTURE.id });
    const text = textOf(node);
    assert.match(text, /Проект целиком/);
    assert.match(text, /Запуск линии холодного кофе/);
    assert.match(text, /В работе/);
    assert.match(text, /в работе 1 из 5 подзадач; ждёт вашего ответа: 1/);
    assert.match(text, /Руководитель: разбил на 5 подзадач, собрано 1/);
    assert.match(text, /20%/);
    assert.match(text, /этап: Продажи/);
    assert.match(text, /Вопросы и одобрения: 4/);
    assert.match(text, /Что сделано/);
    // Дерево: 5 подзадач, статусы, исполнители, результаты, блокировки.
    const rows = byAttr(node, 'data-subtask');
    assert.equal(rows.length, 5);
    const row3 = byAttr(node, 'data-subtask', 't_b38a0003')[0];
    assert.ok(row3);
    assert.match(textOf(row3), /Согласовать упаковку и наклейки/);
    assert.match(textOf(row3), /Стоит:/);
    assert.match(textOf(row3), /снимает: вы \(владелец\)/);
    assert.match(textOf(row3), /подзадача 2 из 5/);
    const link = byClass(row3, 'w38-sub__title')[0];
    assert.equal(link.getAttribute('href'), '#/room/cafe/request/t_b38a0003');
    const row2 = byAttr(node, 'data-subtask', 't_b38a0002')[0];
    assert.match(textOf(row2), /Результат: Рецепт на 300 мл утверждён/);
    assert.match(textOf(row2), /коммит a1b2c3d/);
    // Что ждёт вас: вопросы/лимит/действие/блокировки.
    const wait = byAttr(node, 'data-wait-kind');
    const kinds = wait.map((x) => x.getAttribute('data-wait-kind'));
    assert.ok(kinds.includes('limit'));
    assert.ok(kinds.includes('action'));
    assert.ok(kinds.includes('question'));
    assert.ok(wait.length >= 4);
    // Исполнение: готово 1 из 5, в свёрнутом виде — одна строка-итог.
    assert.match(textOf(node), /Сделано 1 из 5/);
  } finally { uninstallFakeDom(); }
});

test('строка «Руководитель: разбил на N подзадач, собрано M» со ссылкой', () => {
  installFakeDom();
  patchDom();
  try {
    const node = buildLeadSummaryBlock(FIXTURE, { roomId: 'cafe' });
    assert.ok(node);
    assert.match(textOf(node), /Руководитель: разбил на 5 подзадач, собрано 1/);
    const link = byClass(node, 'w38-proj-link')[0];
    assert.equal(link.getAttribute('href'), '#/room/cafe/project/t_b38a0001');
    assert.equal(buildLeadSummaryBlock({ id: 't_1' }, { roomId: 'cafe' }), null);
  } finally { uninstallFakeDom(); }
});

test('блок «Что сделано» берёт данные из execution (K7), свёрнут и раскрывает внимание первым', () => {
  installFakeDom();
  patchDom();
  try {
    const node = buildExecutionBlock(FIXTURE.execution, FIXTURE, { requestId: FIXTURE.id });
    assert.ok(node);
    assert.equal(node.getAttribute('data-execution'), '5');
    assert.equal(node.getAttribute('data-open'), '0', 'по умолчанию свёрнут');
    assert.match(textOf(node), /Что сделано/);
    assert.match(textOf(node), /Сделано 1 из 5 · последнее: /);
    assert.equal(byClass(node, 'w38-exec__row').length, 0, 'строки не строятся, пока свёрнуто');
    const btn = byClass(node, 'sec__toggle')[0];
    assert.ok(btn, 'заголовок — кнопка');
    btn.dispatch('click');
    assert.equal(node.getAttribute('data-open'), '1');
    const rows = byClass(node, 'w38-exec__row');
    assert.equal(rows.length, 5);
    assert.equal(rows[0].getAttribute('data-exec-item'), 't_b38a0003', 'сначала то, что требует внимания');
    assert.equal(rows[rows.length - 1].getAttribute('data-exec-item'), 't_b38a0002', 'готовое — в конце');
    assert.match(textOf(node), /Рецепт на 300 мл утверждён/);
    assert.equal(buildExecutionBlock({ total: 0, items: [] }, FIXTURE), null);
  } finally { uninstallFakeDom(); }
});

test('вьюха проекта монтируется и читает GET /api/requests/<root>', async () => {
  installFakeDom();
  patchDom();
  try {
    const el = globalThis.document.createElement('main');
    const asked = [];
    const api = { async get(path) { asked.push(path); return FIXTURE; } };
    const inst = await mount(el, {
      route: { roomId: 'cafe', id: 't_b38a0001' }, params: { id: 't_b38a0001' },
      api, room: { id: 'cafe', title: 'Лето' }, toast: () => {},
    });
    assert.deepEqual(asked, ['/api/requests/t_b38a0001']);
    assert.match(textOf(el), /Проект целиком/);
    assert.match(textOf(el), /Руководитель: разбил на 5 подзадач, собрано 1/);
    inst.unmount();
  } finally { uninstallFakeDom(); }
});
