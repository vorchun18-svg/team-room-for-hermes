/**
 * w38-critic.test.mjs — волна 38, критик: регрессии стыка клиент↔сервер.
 *
 * Проверяет исправленные дефекты P3:
 *   • экран «Проект целиком» открывается после страницы задачи (304 по общему
 *     ETag не оставляет вечный скелетон);
 *   • openQuestionsOf считает вопросы по новому полю questions_open (скрытые
 *     привратником старые open_questions не попадают в предупреждение);
 *   • blockedCards видит заблокированные подзадачи проекта (K2/K5);
 *   • блок «Нужен ваш ответ» сворачивается общим компонентом (.sec__toggle).
 *
 *   node --test tests/w38-critic.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { installFakeDom, uninstallFakeDom, FakeElement } from './fake-dom.mjs';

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

test('проект целиком: 304 на первом заходе не оставляет скелетон', async () => {
  installFakeDom();
  patchDom();
  try {
    const { mount } = await import('../web/js/views/project.js');
    const el = globalThis.document.createElement('main');
    const calls = [];
    const api = {
      async get(path, opts) {
        calls.push({ path, etag: Boolean(opts && opts.etag) });
        if (opts && opts.etag) return { notModified: true };
        return FIXTURE;
      },
    };
    const inst = await mount(el, {
      route: { roomId: 'cafe', id: 't_b38a0001' }, params: { id: 't_b38a0001' },
      api, room: { id: 'cafe', title: 'Лето' }, toast: () => {},
    });
    assert.deepEqual(calls, [{ path: '/api/requests/t_b38a0001', etag: false }],
      'первый заход запрашивает полную деталь, а не условный GET по чужому ETag');
    assert.equal(byClass(el, 'w38-proj').length, 1, 'экран проекта отрисован, не скелетон');
    assert.equal(findAll(el, (n) => String(n.className || '').includes('skeleton')).length, 0);
    inst.unmount();
  } finally { uninstallFakeDom(); }
});

test('openQuestionsOf: questions_open важнее старых open_questions', async () => {
  installFakeDom();
  patchDom();
  try {
    const { openQuestionsOf } = await import('../web/js/views/request-status.js');
    const detail = {
      questions_open: [],
      open_questions: [
        { id: 'q1', text: 'Старый скрытый', answered: false, state: 'open' },
        { id: 'q2', text: 'Старый скрытый 2', answered: false, gate_hidden: true, state: 'open' },
      ],
    };
    assert.equal(openQuestionsOf(detail), 0, 'привратник скрыл вопросы — предупреждать не о чем');
    assert.equal(openQuestionsOf({ open_questions: [{ id: 'q3', answered: false, state: 'open' }] }), 1);
  } finally { uninstallFakeDom(); }
});

test('blockedCards: заблокированная подзадача проекта видна как ожидающая', async () => {
  try {
    const { blockedCards } = await import('../web/js/views/backlog-model.js');
    const detail = {
      id: 't_root', title: 'Проект',
      tree: [{ id: 't_root', status: 'done', title: 'Проект' }],
      subtasks: [
        { id: 't_sub', title: 'Упаковка', status: 'blocked', assignee: 'coder',
          updated_at: 100, blocked: { kind: 'needs_input', reason: 'Ждём «да» на удаление' } },
        { id: 't_ok', title: 'Меню', status: 'done' },
      ],
    };
    const cards = blockedCards([detail]);
    assert.equal(cards.length, 1);
    assert.equal(cards[0].task_id, 't_sub');
    assert.match(cards[0].hint, /Ждём «да»/);
  } finally { /* без DOM */ }
});

test('блок «Нужен ваш ответ» сворачивается общим компонентом', async () => {
  installFakeDom();
  patchDom();
  try {
    const { buildQuestionsBlock } = await import('../web/js/views/w38-questions.js');
    const node = buildQuestionsBlock({
      id: 't_c1', questions_open: [
        { id: 'q1', text: 'Как принимать оплату за холодный кофе?', why: 'От этого зависит заказ кассы.',
          options: [{ id: 'o1', label: 'На кассе', recommended: true }], recommendation: 'На кассе',
          blocking: true, from: 'team-director', asked_at: 100 },
      ],
      questions_closed_auto: [], questions_summary: { open: 1, blocking: 1, auto_closed: 0 },
      needs_you_count: { questions: 1, total: 1 },
    }, { requestId: 't_c1', roomId: 'cafe' });
    assert.ok(node);
    const toggles = byClass(node, 'sec__toggle');
    assert.equal(toggles.length, 1, 'у блока есть общий переключатель сворачивания');
    assert.equal(toggles[0].getAttribute('aria-expanded'), 'true');
    toggles[0].dispatch('click');
    assert.equal(toggles[0].getAttribute('aria-expanded'), 'false');
  } finally { uninstallFakeDom(); }
});
