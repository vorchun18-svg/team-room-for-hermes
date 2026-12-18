/**
 * w38-approvals.test.mjs — 1.15.2: «Вопросы и одобрения».
 *
 * Проверяет:
 *   • заголовок/бейдж «Вопросы и одобрения: N» и два подраздела:
 *     «Нужен ваш ответ» (вопросы, блокировки, лимиты) и «Согласовать»
 *     (шаги, решения, разрешения);
 *   • предложенные ответы у каждого вопроса: рекомендуемый выделен, клик —
 *     штатный ответ (`answer_option` / `answer` / `answer_custom`), кнопка
 *     «На ваше усмотрение, действуйте» отправляет «на усмотрение руководителя»,
 *     поле ввода подписано «Свой вариант»;
 *   • свёрнутая строка «Принято, передано руководителю (N)» с временем и
 *     «Вернуть» → `consent_undo`; автоподтверждение с пометкой и датой;
 *   • шаг в состоянии answered/автоподтверждённый не попадает в блок и счётчик;
 *   • сомнительное совпадение — одна строка, пометка «руководитель не ответил».
 *
 *   node --test tests/w38-approvals.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { installFakeDom, uninstallFakeDom, FakeElement } from './fake-dom.mjs';
import {
  waitingModel, waitingGroups, consentItemsOf, acceptedConsentLine,
  proposedAnswersOf, normalizeQuestion, waitingCountAll,
} from '../web/js/views/w38-model.js';
import {
  buildQuestionsBlock, proposedAnswerBody, consentUndoBody,
} from '../web/js/views/w38-questions.js';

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

const Q1 = {
  id: 'q_laundry1', text: 'Доставка на старте: только самовывоз или сразу курьер по городу?',
  why: 'От этого зависит цена доставки в прайсе.', blocking: true, source: 'card',
  from: 'team-director', asked_at: 1797000000, clear: true, clear_issues: [],
  options: [
    { id: 'o1', label: 'Курьер по городу', recommended: true, consequence: 'Быстрее, но дороже' },
    { id: 'o2', label: 'Самовывоз', recommended: false, consequence: 'Дешевле' },
  ],
  recommendation: 'Курьер по городу',
  proposed_answers: [
    { id: 'p1', text: 'Курьер по городу', recommended: true, why: 'Быстрее, но дороже', option_id: 'o1' },
    { id: 'p2', text: 'Самовывоз', recommended: false, why: 'Дешевле', option_id: 'o2' },
    { id: 'discretion', text: 'На ваше усмотрение, действуйте', recommended: false, why: 'Агент решит сам', kind: 'discretion' },
  ],
};
const Q_YES = {
  id: 'q_yes1', text: 'Подтверждаете запуск сборки на сервере?',
  why: 'Без запуска сборка не начнётся.', blocking: false, source: 'card',
  clear: true, clear_issues: [], options: [], recommendation: '',
  proposed_answers: [
    { id: 'p1', text: 'Да', recommended: true, why: 'согласиться и продолжить' },
    { id: 'p2', text: 'Нет', recommended: false, why: 'отказаться' },
    { id: 'discretion', text: 'На ваше усмотрение, действуйте', recommended: false, why: 'Агент решит сам', kind: 'discretion' },
  ],
};

const DETAIL = {
  id: 't_laundry01', room: 'laundry', board_column: 'working', status: 'done',
  questions_open: [Q1, Q_YES],
  decisions: [
    { id: 'd_prop', text: 'Ставим сушильную машину у входа в зал', why: 'Рядом со входом.',
      status: 'proposed', open: true, needs_answer: true },
  ],
  approvals: [],
  next_steps: [
    { id: 'ns_1', text: 'Слить ветку auth в основную и прогнать тесты', state: 'open', needs_you: true },
  ],
  blocked_waiting: [
    { id: 't_card1', card_id: 't_card1', kind: 'action', blocked_card: true,
      title: 'Ночная уборка в зале', assignee: 'ornith', who: 'owner', done_button: true,
      instruction: 'Жду «да» на список из 10 влитых worktree.', yes_label: 'Да', no_label: 'Нет',
      custom_answer: true },
  ],
  limits: [],
  needs_you_items: [],
  needs_you_count: { questions: 2, decisions: 1, approvals: 0, steps: 1, blocked: 1, total: 5 },
  consent_items: [],
  consent_count: 0,
  questions_closed_auto: [],
  questions_summary: { open: 2, blocking: 1, auto_closed: 0 },
};

function stand(detail = DETAIL) {
  installFakeDom();
  patchDom();
  const posted = [];
  const toasts = [];
  const api = { async post(path, body) { posted.push({ path, body }); return { ok: true }; } };
  const node = buildQuestionsBlock(detail, {
    requestId: detail.id, roomId: detail.room || 'laundry', api,
    toast: (m, k) => toasts.push({ m, k }),
    refresh: async () => {}, keepValues: new Map(),
  });
  return { node, posted, toasts };
}

test('заголовок «Вопросы и одобрения» и два подраздела: «Нужен ваш ответ» и «Согласовать»', () => {
  const s = stand();
  try {
    assert.ok(s.node);
    assert.equal(s.node.getAttribute('data-wait-total'), '5');
    const text = textOf(s.node);
    assert.match(text, /Вопросы и одобрения: 5/);
    assert.doesNotMatch(text, /Ждёт вас/);
    const respond = byAttr(s.node, 'data-wait-section', 'respond');
    const approve = byAttr(s.node, 'data-wait-section', 'approve');
    assert.equal(respond.length, 1);
    assert.equal(approve.length, 1);
    assert.match(textOf(respond[0]), /Нужен ваш ответ \(3\)/);
    assert.equal(byAttr(respond[0], 'data-wait-kind', 'question').length, 2);
    assert.equal(byAttr(respond[0], 'data-wait-kind', 'blocked').length, 1);
    assert.match(textOf(approve[0]), /Согласовать \(2\)/);
    assert.equal(byAttr(approve[0], 'data-wait-kind', 'step').length, 1);
    assert.equal(byAttr(approve[0], 'data-wait-kind', 'decision').length, 1);
    // вопрос не попал в «Согласовать», шаг — в «Нужен ваш ответ»
    assert.equal(byAttr(respond[0], 'data-wait-kind', 'step').length, 0);
    assert.equal(byAttr(approve[0], 'data-wait-kind', 'question').length, 0);
  } finally { uninstallFakeDom(); }
});

test('предложенные ответы: рекомендуемый выделен, клик — штатный ответ, «Свой вариант»', async () => {
  const s = stand();
  try {
    const q1 = byAttr(s.node, 'data-question-id', 'q_laundry1')[0];
    assert.ok(q1);
    const proposed = byClass(q1, 'w38-q__proposed');
    assert.equal(proposed.length, 2);
    assert.equal(proposed[0].getAttribute('data-recommended'), '1');
    assert.ok(classes(proposed[0]).includes('w38-q__option--rec'));
    assert.match(textOf(proposed[0]), /Курьер по городу/);
    assert.match(textOf(proposed[0]), /рекомендуется/);
    assert.equal(proposed[1].getAttribute('data-recommended'), '0');
    // «На ваше усмотрение, действуйте» — отдельная кнопка
    const disc = byClass(q1, 'w38-q__discretion');
    assert.equal(disc.length, 1);
    assert.match(textOf(disc[0]), /На ваше усмотрение, действуйте/);
    // поле ввода «Свой вариант»
    const label = byAttr(q1, 'data-own-label', '1')[0];
    assert.ok(label);
    assert.match(textOf(label), /Свой вариант/);
    const ta = byClass(q1, 'w38-q__input')[0];
    assert.equal(ta.getAttribute('placeholder'), 'Свой вариант');
    // клик по рекомендуемому — answer_option с id варианта
    click(proposed[0]);
    await tick();
    assert.deepEqual(s.posted[0], {
      path: '/api/requests/t_laundry01/actions',
      body: { action: 'answer_option', question_id: 'q_laundry1', option_id: 'o1' },
    });
    // клик по «На ваше усмотрение» — штатный ответ текстом
    click(disc[0]);
    await tick();
    const last = s.posted[s.posted.length - 1];
    assert.equal(last.body.action, 'answer_custom');
    assert.equal(last.body.question_id, 'q_laundry1');
    assert.equal(last.body.text, 'на усмотрение руководителя');
  } finally { uninstallFakeDom(); }
});

test('вопрос «да/нет»: кнопки Да/Нет и «На ваше усмотрение»; тело ответа — answer', () => {
  const rows = proposedAnswersOf({ text: Q_YES.text, why: Q_YES.why, options: [] });
  assert.deepEqual(rows.slice(0, 2).map((x) => x.text), ['Да', 'Нет']);
  assert.equal(rows[0].recommended, true);
  assert.equal(rows[rows.length - 1].kind, 'discretion');
  assert.deepEqual(proposedAnswerBody({ id: 'q_1', options: [] }, rows[0]),
    { action: 'answer', question_id: 'q_1', text: 'Да' });
  assert.deepEqual(proposedAnswerBody({ id: 'q_2', options: [{ id: 'o1' }] },
    { kind: 'discretion', text: 'На ваше усмотрение, действуйте' }),
  { action: 'answer_custom', question_id: 'q_2', text: 'на усмотрение руководителя' });
  const s = stand();
  try {
    const qYes = byAttr(s.node, 'data-question-id', 'q_yes1')[0];
    const buttons = byClass(qYes, 'w38-q__proposed');
    assert.deepEqual(buttons.map((b) => textOf(b).replace('рекомендуется', '')), ['Да', 'Нет']);
    assert.ok(byClass(qYes, 'w38-q__discretion').length === 1);
  } finally { uninstallFakeDom(); }
});

test('«Принято, передано руководителю (N)»: время, автоподтверждение и «Вернуть» → consent_undo', async () => {
  const detail = {
    ...DETAIL,
    next_steps: [],
    blocked_waiting: [],
    limits: [],
    decisions: [],
    questions_open: [],
    questions_closed_auto: [],
    needs_you_count: { questions: 0, decisions: 0, approvals: 0, steps: 0, blocked: 0, total: 0 },
    consent_items: [
      { kind: 'step', id: 'ns_7', title: 'Слить ветку auth в основную и прогнать тесты',
        label: 'Принято, передано руководителю', auto: false, at: 1797000500,
        time_text: '18.12 в 14:05',
        undo: { action: 'consent_undo', target: { kind: 'step', id: 'ns_7' } } },
      { kind: 'step', id: 'ns_8', title: 'Проверить состав и аллергены на этикетке',
        label: 'подтверждено автоматически: вы уже согласились 17.12.2026', auto: true,
        at: 1797000100, time_text: '17.12 в 08:00',
        undo: { action: 'consent_undo', target: { kind: 'step', id: 'ns_8' } } },
    ],
    consent_count: 2,
  };
  assert.equal(acceptedConsentLine(2), 'Принято, передано руководителю (2)');
  assert.equal(consentItemsOf(detail).length, 2);
  const s = stand(detail);
  try {
    assert.ok(s.node);
    const text = textOf(s.node);
    assert.match(text, /Принято, передано руководителю \(2\)/);
    assert.match(text, /Принято, передано руководителю · 18\.12 в 14:05/);
    assert.match(text, /подтверждено автоматически: вы уже согласились 17\.12\.2026/);
    assert.equal(s.node.getAttribute('data-accepted-count'), '2');
    const rows = byClass(s.node, 'w38-accepted__row');
    assert.equal(rows.length, 2);
    assert.equal(rows[0].getAttribute('data-consent-auto'), '0');
    assert.equal(rows[1].getAttribute('data-consent-auto'), '1');
    const undo = byAttr(s.node, 'data-action', 'consent-undo')[0];
    assert.ok(undo);
    assert.match(textOf(undo), /Вернуть/);
    click(undo);
    await tick();
    assert.deepEqual(s.posted[0], {
      path: '/api/requests/t_laundry01/actions',
      body: { action: 'consent_undo', target: { kind: 'step', id: 'ns_7' } },
    });
    assert.deepEqual(consentUndoBody({ kind: 'decision', id: 'd_1' }),
      { action: 'consent_undo', target: { kind: 'decision', id: 'd_1' } });
  } finally { uninstallFakeDom(); }
});

test('шаг answered/автоподтверждённый и дубль не входят в блок и счётчик', () => {
  const detail = {
    ...DETAIL,
    next_steps: [
      { id: 'ns_done', text: 'Уже согласован', state: 'answered', needs_you: false,
        user_action: { kind: 'agree' } },
      { id: 'ns_auto', text: 'Подтверждён автоматически', state: 'done', auto_confirmed: true,
        needs_you: false },
      { id: 'ns_dup', text: 'Дубликат', state: 'open', gate_duplicate: true, needs_you: false },
      { id: 'ns_open', text: 'Слить ветку auth в основную и прогнать тесты', state: 'open',
        needs_you: true },
    ],
    needs_you_count: { questions: 2, decisions: 1, approvals: 0, steps: 1, blocked: 1, total: 5 },
  };
  const model = waitingModel(detail);
  assert.equal(model.total, detail.needs_you_count.total);
  assert.equal(model.count, detail.needs_you_count.total, 'число пунктов блока = счётчик');
  const steps = model.items.filter((x) => x.kind === 'step');
  assert.deepEqual(steps.map((x) => x.id), ['ns_open']);
  const groups = waitingGroups(detail);
  assert.equal(groups.respond.length, 3, '2 вопроса и блокировка');
  assert.equal(groups.approve.length, 2, 'решение и один открытый шаг');
  assert.equal(waitingCountAll(detail), detail.needs_you_count.total);
});

test('сомнительное совпадение — одна строка; просроченный шаг — «руководитель не ответил»', () => {
  const detail = {
    ...DETAIL,
    questions_open: [],
    decisions: [],
    blocked_waiting: [],
    limits: [],
    needs_you_count: { questions: 0, decisions: 0, approvals: 0, steps: 2, blocked: 0, total: 2 },
    next_steps: [
      { id: 'ns_sus', text: 'Слить ветку auth в основную и прогнать тесты', state: 'open',
        needs_you: true, gate_suspect: { at: 1797000000, text: 'Слить ветку auth и тесты',
          line: 'Похоже, вы уже согласовали это 17.12.2026: «Слить ветку auth и тесты». Если это другое — согласуйте ещё раз.' } },
      { id: 'ns_over', text: 'Проверить состав и аллергены на этикетке', state: 'open',
        needs_you: true, returned_no_reply: true, no_reply_note: 'руководитель не ответил' },
    ],
  };
  const s = stand(detail);
  try {
    const sus = byAttr(s.node, 'data-gate-suspect', '1');
    assert.equal(sus.length, 1);
    assert.match(textOf(sus[0]), /Похоже, вы уже согласовали это 17\.12\.2026/);
    assert.match(textOf(sus[0]), /согласуйте ещё раз/);
    const noReply = byAttr(s.node, 'data-no-reply', '1');
    assert.equal(noReply.length, 1);
    assert.match(textOf(noReply[0]), /руководитель не ответил/);
  } finally { uninstallFakeDom(); }
});

test('normalizeQuestion даёт proposed_answers из options; ссылка на дубль', () => {
  const q = normalizeQuestion({ id: 'q_x', text: 'Доставка на старте?', why: 'Цена.',
    options: [{ id: 'o1', label: 'Курьер', recommended: true }, { id: 'o2', label: 'Самовывоз' }] });
  assert.equal(q.proposed_answers.length, 3);
  assert.equal(q.proposed_answers[0].recommended, true);
  assert.equal(q.proposed_answers[2].kind, 'discretion');
  const detail = {
    ...DETAIL, questions_open: [], decisions: [], blocked_waiting: [], limits: [],
    needs_you_count: { questions: 0, decisions: 0, approvals: 0, steps: 1, blocked: 0, total: 1 },
    next_steps: [{ id: 'ns_main', text: 'Слить ветку auth в основную и прогнать тесты',
      state: 'open', needs_you: true,
      linked_duplicates: [{ id: 'ns_dup2', text: 'Слить ветку auth в основную (дубль)' }] }],
  };
  const s = stand(detail);
  try {
    const dup = byAttr(s.node, 'data-duplicates', '1');
    assert.equal(dup.length, 1);
    assert.match(textOf(dup[0]), /То же, что основной пункт/);
  } finally { uninstallFakeDom(); }
});
