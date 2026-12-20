/**
 * w39-autonomy.test.mjs — 1.17.0: шкала важности и доверия руководителю.
 *
 * Проверяет:
 *   • метки важности (простое/среднее/важное/необратимое) у каждого пункта
 *     с пояснением «почему»;
 *   • сворачиваемый подраздел «Решил руководитель (N)»: пункт, решение,
 *     правило, время, кнопка «Изменить» → leader_undo;
 *   • счётчик needs_you_count — только владельцу, «решил руководитель» отдельно;
 *   • вопрос без рекомендации не принимается автоматически (уходит в очередь);
 *   • шкала доверия в настройках: 5 уровней, числа с сервера, критерии;
 *   • отсутствие null/undefined в DOM и сырых id в видимом тексте.
 *
 *   node --test tests/w39-autonomy.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { installFakeDom, uninstallFakeDom, FakeElement, FakeText } from './fake-dom.mjs';
import {
  waitingModel, leaderDecidedOf, leaderDecidedCount, leaderQueueOf, importanceOf,
  cleanVisibleText, decisionTrustOf, IMPORTANCE_RU,
} from '../web/js/views/w38-model.js';
import {
  buildQuestionsBlock, importanceBadge, leaderUndoBody,
} from '../web/js/views/w38-questions.js';
import {
  TRUST_LEVELS, trustLevelOf, trustPatchBody, trustPreviewRow, trustPreviewText,
  mountTrustPanel,
} from '../web/js/views/decision-trust.js';

function patchDom() {
  installFakeDom();
  const P = FakeElement.prototype;
  P.append = function append(...nodes) {
    for (const n of nodes) {
      if (n === null || n === undefined) this.appendChild(new FakeText(String(n)));
      else if (typeof n === 'number' || typeof n === 'string') this.appendChild(new FakeText(String(n)));
      else if (Array.isArray(n)) this.append(...n);
      else if (n && typeof n.nodeType === 'number') this.appendChild(n);
    }
  };
  P.removeChild = P.removeChild || function removeChild(node) {
    const i = this.childNodes.indexOf(node);
    if (i !== -1) { this.childNodes.splice(i, 1); node.parentNode = null; }
    return node;
  };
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
const byAttr = (root, name, value) => findAll(root, (n) => n.getAttribute && n.getAttribute(name) === value);
const byAction = (root, action) => byAttr(root, 'data-action', action);
function textOf(node) {
  if (!node) return '';
  if (node.nodeType === 3) return String(node.data || '');
  return (node.childNodes || []).map(textOf).join('');
}
const tick = (ms = 0) => new Promise((r) => setTimeout(r, ms));
const click = (el) => el.dispatch('click', { type: 'click', target: el, preventDefault() {}, stopPropagation() {} });

const IMP = (level, why) => ({ level, label: IMPORTANCE_RU[level], why: why || 'почему', rule_id: 'r_' + level });

const DETAIL = {
  id: 't_cafe01', room: 'cafe', title: 'Меню кофейни', board_column: 'working',
  questions_open: [{
    id: 'q_auto', text: 'Подтверждаете запуск сборки?', why: 'Без запуска сборка не идёт.',
    blocking: false, source: 'card', clear: true, clear_issues: [], options: [],
    recommendation: 'Да',
    proposed_answers: [
      { id: 'p1', text: 'Да', recommended: true },
      { id: 'p2', text: 'Нет', recommended: false },
    ],
    importance: IMP('routine', 'есть рекомендация «Да»'),
  }],
  decisions: [{
    id: 'd_1', text: 'Поправить ТЗ без смены цели', why: 'Уточнение.', status: 'proposed', open: true,
    importance: IMP('medium', 'правило «правка ТЗ»'),
  }],
  approvals: [{
    id: 'ap_1', description: 'Запуск скрипта проверки', command: 'python tools/check.py',
    state: 'pending', actionable: true, actions: [{ id: 'once', label: 'Разрешить один раз' }],
    importance: IMP('important', 'деньги и лимиты'),
  }],
  next_steps: [{
    id: 'ns_1', text: 'Влить PR/merge после зелёного CI', why: 'Сборка.', state: 'open', needs_you: true,
    importance: IMP('routine', 'правило «слияние/PR/merge и проверка CI»'),
  }],
  blocked_waiting: [{
    id: 't_card1', card_id: 't_card1', kind: 'action', blocked_card: true,
    title: 'Удалить ветку feature', assignee: 'coder', who: 'owner', done_button: true,
    instruction: 'Жду «да» на удаление ветки.', yes_label: 'Да', no_label: 'Нет', custom_answer: true,
    importance: IMP('critical', 'правило «удаление данных, файлов, веток или worktree»'),
  }],
  limits: [], needs_you_items: [],
  needs_you_count: { questions: 1, decisions: 1, approvals: 1, steps: 1, blocked: 1, total: 5 },
  consent_items: [], consent_count: 0,
  questions_closed_auto: [],
  questions_summary: { open: 1, blocking: 0, auto_closed: 0 },
  leader_decided_items: [
    { kind: 'step', kind_label: 'Шаг', id: 'ns_auto', title: 'Нарезать карточки t_abc123',
      decision: 'agree', decision_label: 'Согласен', rule_id: 'routine_cards',
      why: 'правило «нарезка и создание карточек»', level: 'routine', level_label: 'простое',
      at: 1797000000, time_text: '01.01 в 10:00', actor: 'leader_auto',
      undo: { action: 'leader_undo', target: { kind: 'step', id: 'ns_auto' } } },
    { kind: 'decision', kind_label: 'Решение', id: 'd_auto', title: 'Поправить ТЗ',
      decision: 'accept', decision_label: 'Принять', rule_id: 'medium_spec',
      why: 'правило «правка ТЗ»', level: 'medium', level_label: 'среднее',
      at: 1797000000, time_text: '01.01 в 10:00', actor: 'leader_auto' },
  ],
  leader_decided_count: 2,
  leader_auto_queue: { at: 1797000000, card_id: 't_lcard', policy: 'ok', items: [
    { kind: 'question', id: 'q_no', title: 'Какой вариант выбрать?', level: 'medium',
      level_label: 'среднее', why: 'варианты без рекомендации', codes: ['answer'] },
  ], count: 1 },
  leader_queue_count: 1,
  decision_trust: { room: 2, task: null, effective: 2, label: 'Простое и среднее', floor: 'critical' },
};

function stand(detail = DETAIL) {
  patchDom();
  const posted = [];
  const toasts = [];
  const api = { async post(path, body) { posted.push({ path, body }); return { ok: true }; } };
  const node = buildQuestionsBlock(detail, {
    requestId: detail.id, roomId: detail.room || 'cafe', api,
    toast: (m, k) => toasts.push({ m, k }), refresh: async () => {}, keepValues: new Map(),
  });
  return { node, posted, toasts };
}

test('метка важности у каждого пункта: 4 уровня, подпись и «почему» в title', () => {
  const s = stand();
  try {
    const badges = findAll(s.node, (n) => n.getAttribute && n.getAttribute('data-importance'));
    const levels = badges.map((b) => b.getAttribute('data-importance'));
    for (const level of ['routine', 'medium', 'important', 'critical']) {
      assert.ok(levels.includes(level), 'нет метки ' + level + ': ' + levels.join(','));
    }
    const labels = badges.map((b) => textOf(b));
    assert.ok(labels.some((t) => t.includes('простое')));
    assert.ok(labels.some((t) => t.includes('среднее')));
    assert.ok(labels.some((t) => t.includes('необратимое')));
    for (const b of badges) {
      assert.match(String(b.getAttribute('title') || ''), /Почему:/);
      assert.match(String(b.getAttribute('data-importance-why') || ''), /./);
    }
    // метка есть у вопроса, решения, разрешения, шага и блокировки
    for (const kind of ['question', 'decision', 'approval', 'step', 'blocked']) {
      const card = byAttr(s.node, 'data-wait-kind', kind)[0];
      assert.ok(card, 'нет карточки ' + kind);
      assert.ok(findAll(card, (n) => n.getAttribute && n.getAttribute('data-importance')).length >= 1,
        'нет метки важности у ' + kind);
    }
  } finally { uninstallFakeDom(); }
});

test('«Решил руководитель (N)»: список, правило, время, кнопка «Изменить» → leader_undo', async () => {
  const s = stand();
  try {
    const box = findAll(s.node, (n) => n.getAttribute && n.getAttribute('data-leader-list') === '2')[0];
    assert.ok(box, 'нет свёрнутого подраздела «Решил руководитель»');
    assert.equal(box.tagName.toLowerCase(), 'details');
    const text = textOf(box);
    assert.match(text, /Решил руководитель \(2\)/);
    assert.match(text, /Нарезать карточки пункт/);
    assert.doesNotMatch(text, /t_abc123/);
    assert.match(text, /правило: routine_cards/);
    assert.match(text, /01\.01 в 10:00/);
    assert.match(text, /Решает руководитель \(ожидает решения\): 1/);
    const btns = byAction(box, 'leader-undo');
    assert.equal(btns.length, 2);
    assert.equal(textOf(btns[0]), 'Изменить');
    click(btns[0]);
    await tick(5);
    assert.equal(s.posted.length, 1);
    assert.equal(s.posted[0].path, '/api/requests/t_cafe01/actions');
    assert.deepEqual(s.posted[0].body,
      { action: 'leader_undo', target: { kind: 'step', id: 'ns_auto' } });
    // запасное тело для записи без undo
    assert.deepEqual(leaderUndoBody({ kind: 'decision', id: 'd_auto' }),
      { action: 'leader_undo', target: { kind: 'decision', id: 'd_auto' } });
  } finally { uninstallFakeDom(); }
});

test('счётчик: needs_you_count только владельцу, «решил руководитель» отдельно', () => {
  const s = stand();
  try {
    assert.equal(s.node.getAttribute('data-wait-total'), '5');
    assert.equal(s.node.getAttribute('data-leader-count'), '2');
    assert.equal(waitingModel(DETAIL).total, 5);
    assert.equal(leaderDecidedCount(DETAIL), 2);
    assert.equal(leaderDecidedOf(DETAIL).length, 2);
    assert.equal(leaderQueueOf(DETAIL).count, 1);
    const text = textOf(s.node);
    assert.match(text, /Вопросы и одобрения: 5/);
    assert.match(text, /Решил руководитель \(2\)/);
    // вопрос из очереди не показан владельцу как ждущий
    assert.ok(!text.includes('Какой вариант выбрать?') || text.includes('ожидает решения'));
  } finally { uninstallFakeDom(); }
});

test('вопрос без рекомендации не принимается автоматически — он в очереди руководителя', () => {
  const detail = {
    ...DETAIL, questions_open: [], decisions: [], approvals: [], next_steps: [], blocked_waiting: [],
    needs_you_count: { questions: 0, decisions: 0, approvals: 0, steps: 0, blocked: 0, total: 0 },
    leader_decided_items: [], leader_decided_count: 0,
    leader_auto_queue: { at: 1797000000, card_id: 't_lcard', policy: 'ok', items: [{
      kind: 'question', id: 'q_no', title: 'Какой вариант доставки выбрать?',
      level: 'medium', level_label: 'среднее', why: 'вариантов несколько, а рекомендации нет',
      options: [{ id: 'o1', label: 'Курьер' }, { id: 'o2', label: 'Самовывоз' }], codes: ['answer'],
    }], count: 1 },
  };
  patchDom();
  try {
    const node = buildQuestionsBlock(detail, {
      requestId: detail.id, roomId: detail.room, api: { post: async () => ({ ok: true }) },
      toast: () => {}, refresh: async () => {}, keepValues: new Map(),
    });
    assert.ok(node);
    const text = textOf(node);
    assert.match(text, /Решил руководитель \(0\)/);
    assert.match(text, /Решает руководитель \(ожидает решения\): 1/);
    // вопрос очереди не рисуется карточкой владельца и не ждёт его ответа
    assert.equal(byAttr(node, 'data-wait-kind', 'question').length, 0);
    assert.equal(byAction(node, 'answer-question').length, 0);
    assert.equal(node.getAttribute('data-wait-total'), '0');
  } finally { uninstallFakeDom(); }
});

test('в DOM нет null/undefined даже с пустыми полями важности', () => {
  const detail = {
    ...DETAIL,
    decisions: [{ id: 'd_bad', text: 'Решение без пояснений', status: 'proposed', open: true,
      importance: { level: 'medium', why: null } }],
    leader_decided_items: [{ kind: 'step', id: 'ns_bare', title: null, decision_label: null,
      why: null, rule_id: null, at: 0 }],
    leader_decided_count: 1,
    leader_auto_queue: { count: 0, items: [] },
  };
  patchDom();
  try {
    const node = buildQuestionsBlock(detail, {
      requestId: detail.id, roomId: detail.room, api: { post: async () => ({ ok: true }) },
      toast: () => {}, refresh: async () => {}, keepValues: new Map(),
    });
    const text = textOf(node);
    assert.doesNotMatch(text, /\bnull\b|\bundefined\b|NaN/);
    const badges = findAll(node, (n) => n.getAttribute && n.getAttribute('data-importance'));
    const medium = badges.find((b) => b.getAttribute('data-importance') === 'medium');
    assert.equal(medium.getAttribute('data-importance'), 'medium');
    assert.ok(!/null/.test(String(medium.getAttribute('title') || '')));
    assert.ok(!/null/.test(textOf(medium)));
  } finally { uninstallFakeDom(); }
});

test('чистый текст без сырых id и модель важности', () => {
  assert.equal(cleanVisibleText('Влить PR по t_abc123 и q_xy'), 'Влить PR по пункт и пункт');
  const imp = importanceOf({ importance: { level: 'critical', why: 'удаление' } });
  assert.equal(imp.level, 'critical');
  assert.equal(imp.label, 'необратимое');
  assert.equal(imp.why, 'удаление');
  assert.equal(importanceOf({}), null);
  const q = leaderQueueOf(DETAIL);
  assert.equal(q.card_id, 't_lcard');
  assert.equal(q.items[0].codes[0], 'answer');
  const b = importanceBadge(null);
  assert.equal(b, null);
  const dt = decisionTrustOf(DETAIL);
  assert.equal(dt.effective, 2);
  assert.equal(dt.label, 'Простое и среднее');
  assert.equal(dt.floor, 'critical');
});

test('шкала доверия: 5 уровней, числа с сервера, критерии и сохранение', async () => {
  assert.equal(TRUST_LEVELS.length, 5);
  assert.equal(TRUST_LEVELS[0].label, 'Всё решаю я');
  assert.equal(TRUST_LEVELS[2].label, 'Простое и среднее');
  assert.equal(TRUST_LEVELS[4].label, 'Всё, кроме необратимого');
  assert.equal(trustLevelOf(9), 2);
  assert.deepEqual(trustPatchBody(3), { decision_trust: 3 });
  const preview = {
    total: 5,
    levels: [
      { level: 0, owner: 5, leader: 0, queue: 0, owner_samples: ['Удалить ветку'] },
      { level: 1, owner: 3, leader: 2, queue: 0 },
      { level: 2, owner: 2, leader: 2, queue: 1, owner_samples: ['Удалить ветку'],
        leader_samples: ['Влить PR'] },
      { level: 3, owner: 2, leader: 2, queue: 1 },
      { level: 4, owner: 1, leader: 3, queue: 1 },
    ],
    criteria: [
      { level: 'routine', label: 'простое', hint: 'Техническое' },
      { level: 'critical', label: 'необратимое', hint: 'Всегда у владельца' },
    ],
    note: 'Числа — по открытым пунктам.',
  };
  assert.equal(trustPreviewText(trustPreviewRow(preview, 2)),
    'Решит руководитель: 2 · ждёт решения руководителя: 1 · останется вам: 2');
  patchDom();
  try {
    const host = document.createElement('div');
    const changes = [];
    const api = {
      async get(path) {
        assert.equal(path, '/api/rooms/cafe/decision-trust');
        return { level: 2, levels: [], criteria: preview.criteria, preview };
      },
      async post() { return { ok: true }; },
    };
    await mountTrustPanel(host, { api, toast: () => {} }, 'cafe', {
      level: 2, onChange: (n) => changes.push(n),
    });
    await tick(5);
    const text = textOf(host);
    assert.match(text, /Всё решаю я/);
    assert.match(text, /Простое и среднее/);
    assert.match(text, /Всё, кроме необратимого/);
    assert.match(text, /Решит руководитель: 2 · ждёт решения руководителя: 1 · останется вам: 2/);
    assert.match(text, /Останется вам, например: Удалить ветку/);
    assert.match(text, /Критерии важности/);
    assert.match(text, /Всегда у владельца/);
    assert.doesNotMatch(text, /\bnull\b|\bundefined\b/);
    const radios = findAll(host, (n) => n.getAttribute && n.getAttribute('data-action') === 'trust-level');
    assert.equal(radios.length, 5);
    const r4 = radios.find((r) => r.getAttribute('data-trust-level') === '4');
    r4.checked = true;
    r4.dispatch('change', { type: 'change', target: r4 });
    await tick(5);
    assert.ok(changes.includes(4));
    const nowText = textOf(host);
    assert.match(nowText, /Решит руководитель: 3 · ждёт решения руководителя: 1 · останется вам: 1/);
  } finally { uninstallFakeDom(); }
});
