/**
 * w38-questions.test.mjs — волна 38 (Д101, Д110, Д103, Д104, Д119):
 * блок «Нужен ваш ответ» в основном поле задачи.
 *
 *   • вопрос крупно: текст, «зачем», варианты, рекомендация, кнопка;
 *   • выбор варианта уходит `answer_option`, свой ответ — `answer_custom`;
 *   • автозакрытые — свёрнутой строкой с «Вернуть» (POST …/questions/<id>/reopen);
 *   • «похоже, ответ уже дан — закрыть?» — строка с кнопкой confirm-close;
 *   • плашки лимита («Сменить модель») и действия владельцу («Сделано»).
 *
 *   node --test tests/w38-questions.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { installFakeDom, uninstallFakeDom, FakeElement } from './fake-dom.mjs';
import {
  buildQuestionsBlock, questionActionPath, answerBodyForQuestion, needDoneBody,
} from '../web/js/views/w38-questions.js';

/* ── mini-DOM helpers ───────────────────────────────────────────────────── */

function patchDom() {
  const P = FakeElement.prototype;
  if (typeof P.append !== 'function') {
    P.append = function append(...nodes) {
      for (const n of nodes) if (n && typeof n.nodeType === 'number') this.appendChild(n);
    };
  }
  if (!('childNodes' in P)) P.childNodes = [];
  if (typeof P.removeChild !== 'function') {
    P.removeChild = function removeChild(node) {
      const i = this.childNodes.indexOf(node);
      if (i !== -1) { this.childNodes.splice(i, 1); node.parentNode = null; }
      return node;
    };
  }
  if (!('childElementCount' in P)) {
    Object.defineProperty(P, 'childElementCount', {
      configurable: true,
      get() { return (this.childNodes || []).filter((n) => n.nodeType === 1).length; },
    });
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
const classes = (n) => String((n.getAttribute && n.getAttribute('class')) || '').split(/\s+/);
const byClass = (root, cls) => findAll(root, (n) => classes(n).includes(cls));
const byAttr = (root, name, value) => findAll(root, (n) => n.getAttribute && n.getAttribute(name) === value);
function textOf(node) {
  if (!node) return '';
  if (node.nodeType === 3) return String(node.data || '');
  return (node.childNodes || []).map(textOf).join('');
}
const tick = (ms = 0) => new Promise((r) => setTimeout(r, ms));
const click = (el) => el.dispatch('click', { type: 'click', target: el, preventDefault() {}, stopPropagation() {} });

const DETAIL = {
  id: 't_b38a0001', room: 'cafe', title: 'Проект',
  questions_open: [
    {
      id: 'q1', text: 'Как принимать оплату за холодный кофе?',
      why: 'От этого зависит заказ кассовой ленты.',
      options: [
        { id: 'opt_cash', label: 'Только на кассе', recommended: true },
        { id: 'opt_qr', label: 'QR-код на стакане', recommended: false },
      ],
      recommendation: 'Только на кассе', from: 'team-director', asked_at: 1796001800,
      blocking: true, source: 'card', linked: [{ agent: 'team-analyst', card_id: 't_b38a0002' }],
      asks_count: 2, clear: true, clear_issues: [],
    },
    {
      id: 'q2', text: 'Стакан 300 мл или 400 мл?', why: 'Объём меняет цену', blocking: false,
      options: [], recommendation: '', from: 'team-ops', asked_at: 1796002400,
      suggest_close: { message_id: 'm_42', excerpt: 'берём 300 мл' },
    },
  ],
  questions_closed_auto: [
    { id: 'q_old', text: 'Делать ли витрину?', reason: 'ответ уже дан',
      closed_by: { message_id: 'm_40', at: 1796001000, excerpt: 'витрину не ставим' } },
  ],
  questions_summary: { open: 2, blocking: 1, auto_closed: 1, linked_duplicates: 1 },
  needs_you_items: [
    { id: 'lim1', kind: 'limit', title: 'Тестер остановлен: кончился лимит провайдера OpenRouter',
      profile: 'team-tester', provider: 'OpenRouter', model: 'openai/gpt-4.1-mini',
      card_id: 't_b38a0005', change_model: true },
    { id: 'act1', kind: 'action', title: 'Подтвердить установку драйвера',
      instruction: 'Нажмите «Да» в окне контроля учётных записей.', who: 'owner',
      card_id: 't_b38a0003', done_button: true },
  ],
  needs_you_count: { questions: 2, actions: 1, limits: 1, total: 4 },
};

function stand(detail = DETAIL) {
  installFakeDom();
  patchDom();
  const posted = [];
  const toasts = [];
  const api = {
    async post(path, body) { posted.push({ path, body }); return { ok: true }; },
  };
  const node = buildQuestionsBlock(detail, {
    requestId: 't_b38a0001', roomId: 'cafe', api,
    toast: (m, k) => toasts.push({ m, k }),
    refresh: async () => {},
    keepValues: new Map(),
  });
  return { node, posted, toasts };
}

test('пустой ответ без вопросов/действий/автозакрытых — блока нет', () => {
  installFakeDom();
  try {
    assert.equal(buildQuestionsBlock({ id: 't_x', questions_open: [], needs_you_items: [], questions_closed_auto: [] }, {}), null);
  } finally { uninstallFakeDom(); }
});

test('вопрос крупно: пояснение, варианты, рекомендация, чипы и привязки', () => {
  const s = stand();
  try {
    assert.equal(s.node.id, 'questions');
    assert.equal(s.node.getAttribute('data-questions-open'), '2');
    const text = textOf(s.node);
    assert.match(text, /Как принимать оплату за холодный кофе\?/);
    assert.match(text, /Зачем это нужно: От этого зависит заказ кассовой ленты\./);
    assert.match(text, /Рекомендация: Только на кассе/);
    assert.match(text, /Вопросы и одобрения: 4/);
    assert.match(text, /Тот же вопрос, ответ будет общим: team-analyst|Тот же вопрос, ответ будет общим/);
    assert.match(text, /спрашивали 2 раз/);
    const cards = byClass(s.node, 'w38-q');
    assert.equal(cards.length, 2);
    assert.equal(cards[0].getAttribute('data-question-id'), 'q1');
    assert.equal(cards[0].getAttribute('data-blocking'), '1');
    const opts = byClass(cards[0], 'w38-q__option');
    assert.equal(opts.length, 2);
    assert.match(textOf(opts[0]), /Только на кассе/);
    assert.match(textOf(opts[0]), /рекомендуется/);
  } finally { uninstallFakeDom(); }
});

test('ответ вариантом и своим текстом уходит в /actions', async () => {
  const s = stand();
  try {
    const q1 = byAttr(s.node, 'data-question-id', 'q1')[0];
    const opt = byClass(q1, 'w38-q__option')[0];
    click(opt);
    await tick();
    assert.deepEqual(s.posted[0], {
      path: '/api/requests/t_b38a0001/actions',
      body: { action: 'answer_option', question_id: 'q1', option_id: 'opt_cash' },
    });
    const ta = byClass(q1, 'w38-q__input')[0];
    ta.value = 'Свой ответ: только на кассе';
    click(byAttr(q1, 'data-action', 'answer-question')[0]);
    await tick();
    const last = s.posted[s.posted.length - 1];
    assert.equal(last.path, '/api/requests/t_b38a0001/actions');
    assert.equal(last.body.action, 'answer_custom');
    assert.equal(last.body.question_id, 'q1');
    assert.equal(last.body.text, 'Свой ответ: только на кассе');
  } finally { uninstallFakeDom(); }
});

test('автозакрытые — свёрнутая строка с «Вернуть» → reopen', async () => {
  const s = stand();
  try {
    const auto = byClass(s.node, 'w38-auto')[0];
    assert.ok(auto, 'блок автозакрытых есть');
    assert.match(textOf(auto), /Закрыто автоматически: 1/);
    assert.match(textOf(auto), /Делать ли витрину\?/);
    const btn = byAttr(auto, 'data-action', 'question-reopen')[0];
    assert.ok(btn);
    click(btn);
    await tick();
    assert.equal(s.posted[0].path, '/api/requests/t_b38a0001/questions/q_old/reopen');
    assert.deepEqual(s.posted[0].body, {});
  } finally { uninstallFakeDom(); }
});

test('«похоже, ответ уже дан — закрыть?» → confirm-close', async () => {
  const s = stand();
  try {
    const q2 = byAttr(s.node, 'data-question-id', 'q2')[0];
    const box = byClass(q2, 'w38-q__suggest')[0];
    assert.ok(box);
    assert.match(textOf(box), /Похоже, ответ уже дан/);
    assert.match(textOf(box), /берём 300 мл/);
    const btn = byAttr(box, 'data-action', 'question-confirm-close')[0];
    click(btn);
    await tick();
    assert.equal(s.posted[0].path, '/api/requests/t_b38a0001/questions/q2/confirm-close');
    assert.equal(s.posted[0].body.message_id, 'm_42');
  } finally { uninstallFakeDom(); }
});

test('плашка лимита с «Сменить модель» и действие владельцу с «Сделано»', async () => {
  const s = stand();
  try {
    const limit = byAttr(s.node, 'data-need-kind', 'limit')[0];
    assert.ok(limit);
    assert.match(textOf(limit), /Тестер остановлен: кончился лимит провайдера OpenRouter/);
    assert.match(textOf(limit), /кончился лимит/);
    assert.match(textOf(limit), /модель: openai\/gpt-4\.1-mini/);
    assert.equal(byAttr(limit, 'data-action', 'need-change-model').length, 1);

    const action = byAttr(s.node, 'data-need-kind', 'action')[0];
    assert.ok(action);
    assert.match(textOf(action), /Подтвердить установку драйвера/);
    assert.match(textOf(action), /Нажмите «Да»/);
    assert.match(textOf(action), /кто снимает: вы \(владелец\)/);
    click(byAttr(action, 'data-action', 'need-done')[0]);
    await tick();
    const sent = s.posted[s.posted.length - 1];
    assert.equal(sent.path, '/api/requests/t_b38a0001/actions');
    assert.equal(sent.body.action, 'unblock');
    assert.equal(sent.body.task_id, 't_b38a0003');
    assert.equal(sent.body.item_id, 'act1');
  } finally { uninstallFakeDom(); }
});

test('адреса и тела действий — чистые функции', () => {
  assert.equal(questionActionPath('t_1', 'q_2', 'reopen'), '/api/requests/t_1/questions/q_2/reopen');
  assert.equal(questionActionPath('t_1', 'q_2', 'confirm-close'), '/api/requests/t_1/questions/q_2/confirm-close');
  assert.deepEqual(answerBodyForQuestion({ id: 'q', options: [{ id: 'o' }] }, 'текст'),
    { action: 'answer_custom', question_id: 'q', text: 'текст' });
  assert.deepEqual(answerBodyForQuestion({ id: 'q', options: [] }, 'текст'),
    { action: 'answer', question_id: 'q', text: 'текст' });
  assert.deepEqual(needDoneBody({ id: 'a', kind: 'action', card_id: 't_3' }),
    { action: 'unblock', task_id: 't_3', item_id: 'a', need_kind: 'action' });
  assert.equal(needDoneBody({ id: 'a' }), null);
});
