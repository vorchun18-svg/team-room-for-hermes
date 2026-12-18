/**
 * w38-fix-waiting.test.mjs — блок «Ждёт вас: N» в основном поле задачи и
 * привратник без ложных закрытий (клиентская часть).
 *
 * Проверяет:
 *   • число в блоке равно `needs_you_count.total`, все виды пунктов внутри:
 *     вопросы, решения proposed, шаги needs_you, блокировки карточек, лимиты,
 *     согласования, действия владельцу;
 *   • карточка блокировки: причина из карточки, кнопки «Да, удалять» / «Нет» /
 *     «Свой ответ»; ответ уходит карточке комментарием и снимает блокировку
 *     (`comment` + `unblock`);
 *   • решения и шаги шлют рабочие действия;
 *   • клик по бейджу раскрывает блок «Ждёт вас» (`openSection`/reveal).
 *
 *   node --test tests/w38-fix-waiting.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { installFakeDom, uninstallFakeDom, FakeElement } from './fake-dom.mjs';
import {
  waitingModel, waitingCountAll, blockedYesLabel,
} from '../web/js/views/w38-model.js';
import {
  buildQuestionsBlock, cardAnswerPosts, revealWaitingBlock,
} from '../web/js/views/w38-questions.js';
import { createSection, openSection } from '../web/js/views/section-collapse.js';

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

const LIVE_LIKE = {
  id: 't_fix00001', room: 'razrabotka', title: 'Разработка платформы',
  board_column: 'working', status: 'done',
  questions_open: [],
  decisions: [
    { id: 'd_ok', text: 'Docker по полному пути', status: 'superseded', open: false, needs_you: false },
    { id: 'd_prop', text: 'Ставим Docker Desktop на ПК', why: 'Без него не собрать проект.',
      status: 'proposed', open: true, needs_answer: true,
      actions: [{ action: 'accept', label: 'Принять' }, { action: 'reject', label: 'Отклонить' }] },
  ],
  approvals: [
    { id: 'ap_1', state: 'pending', needs_you: true, description: 'Запуск скрипта сборки',
      profile: 'coder', command: 'python build.py', actions: [
        { id: 'once', label: 'Разрешить один раз' }, { id: 'always', label: 'Разрешать всегда' },
        { id: 'deny', label: 'Запретить' }] },
  ],
  next_steps: [
    { id: 'ns_1', text: 'Слить fix/q4-staff-messages-auth в platform/b3 и прогнать тесты',
      state: 'open', needs_you: true },
    { id: 'ns_2', text: 'Слить fix/q2-owner-flag и 11 веток feat/* по очереди с вердиктом критика',
      state: 'open', needs_you: true },
    { id: 'ns_3', text: 'Поручить критику повторить сверку по 7 пунктам «no»',
      state: 'open', needs_you: true },
    { id: 'ns_4', text: 'Починить PATH git-bash для Docker', state: 'open', needs_you: true,
      from_question: 'q_f1e8e9c1', question: { id: 'q_f1e8e9c1',
        text: 'Подтвердить: вызываем Docker по полному пути, пока PATH git-bash не исправлен?' } },
  ],
  blocked_waiting: [
    { id: 't_28e34b3b', card_id: 't_28e34b3b', kind: 'action', blocked_card: true,
      title: '1.5 Копия вне C:, ночной git bundle, уборка влитых worktree',
      assignee: 'ornith', who: 'owner', done_button: true,
      instruction: 'Пункт 1.5.П3: жду «да» Михаила на список из 10 влитых worktree — список в комментариях к карточке.',
      yes_label: 'Да, удалять', no_label: 'Нет', custom_answer: true },
  ],
  limits: [
    { id: 'limit:t_lim', kind: 'limit', card_id: 't_lim', title: 'tester остановлен: кончился лимит провайдера OpenRouter',
      profile: 'tester', provider: 'OpenRouter', model: 'openai/gpt-4.1-mini', change_model: true },
  ],
  needs_you_items: [
    { id: 'act_uac', kind: 'action', card_id: 't_uac', title: 'Подтвердить окно UAC',
      instruction: 'Нажмите «Да» в окне контроля учётных записей.', who: 'owner', done_button: true },
  ],
  needs_you_count: { questions: 0, decisions: 1, approvals: 1, steps: 4, blocked: 2, total: 9 },
};

function stand(detail) {
  installFakeDom();
  patchDom();
  const posted = [];
  const toasts = [];
  const api = {
    async post(path, body) { posted.push({ path, body }); return { ok: true }; },
  };
  const node = buildQuestionsBlock(detail, {
    requestId: detail.id, roomId: detail.room || 'razrabotka', api,
    toast: (m, k) => toasts.push({ m, k }),
    refresh: async () => {},
    keepValues: new Map(),
  });
  return { node, posted, toasts };
}

test('Ждёт вас: N равно needs_you_count.total, внутри все виды пунктов', () => {
  const m = waitingModel(LIVE_LIKE);
  assert.equal(m.total, LIVE_LIKE.needs_you_count.total);
  assert.equal(m.count, LIVE_LIKE.needs_you_count.total, 'число пунктов равно итогу сервера');
  const kinds = m.items.map((x) => x.kind).sort();
  assert.deepEqual(kinds, ['action', 'approval', 'blocked', 'decision', 'limit',
    'step', 'step', 'step', 'step'].sort());

  const s = stand(LIVE_LIKE);
  try {
    assert.ok(s.node);
    assert.equal(s.node.getAttribute('data-wait-total'), '9');
    assert.equal(s.node.getAttribute('data-wait-items'), '9');
    assert.match(textOf(s.node), /Вопросы и одобрения: 9/);
    assert.equal(byAttr(s.node, 'data-wait-kind', 'blocked').length, 1);
    assert.equal(byAttr(s.node, 'data-wait-kind', 'step').length, 4);
    assert.equal(byAttr(s.node, 'data-wait-kind', 'decision').length, 1);
    assert.equal(byAttr(s.node, 'data-wait-kind', 'approval').length, 1);
    assert.equal(byAttr(s.node, 'data-need-kind', 'limit').length, 1);
    assert.equal(byAttr(s.node, 'data-need-kind', 'action').length, 1);
  } finally { uninstallFakeDom(); }
});

test('t_61c42d44: четыре шага, карточка 1.5 с причиной и восстановленный вопрос', () => {
  const detail = {
    ...LIVE_LIKE,
    id: 't_61c42d44', room: 'razrabotka',
    questions_open: [
      { id: 'q_f1e8e9c1', blocking: false,
        text: 'Подтвердить: вызываем Docker по полному пути, пока PATH git-bash не исправлен?',
        why: 'Без этого сборка и скрипты не найдут docker.', from: 'default',
        source: 'card', options: [], linked: [], asks_count: 1, clear: true, clear_issues: [] },
    ],
    decisions: [], approvals: [], limits: [], needs_you_items: [],
    needs_you_count: { questions: 1, decisions: 0, approvals: 0, steps: 4, blocked: 1, total: 6 },
  };
  const m = waitingModel(detail);
  assert.equal(m.total, 6);
  assert.equal(m.count, 6);
  assert.equal(m.items.filter((x) => x.kind === 'step').length, 4);
  assert.equal(m.items.filter((x) => x.kind === 'blocked').length, 1);
  assert.equal(m.items.filter((x) => x.kind === 'question').length, 1);

  const s = stand(detail);
  try {
    const text = textOf(s.node);
    assert.match(text, /Вопросы и одобрения: 6/);
    assert.match(text, /Слить fix\/q4-staff-messages-auth/);
    assert.match(text, /Починить PATH git-bash для Docker/);
    assert.match(text, /Вопрос к шагу: Подтвердить: вызываем Docker/);
    assert.match(text, /жду «да» Михаила на список из 10 влитых worktree/);
    assert.match(text, /Подтвердить: вызываем Docker по полному пути/);
    const blocked = byAttr(s.node, 'data-wait-kind', 'blocked')[0];
    assert.match(textOf(blocked), /Да, удалять/);
    assert.match(textOf(blocked), /Нет/);
    assert.match(textOf(blocked), /Свой ответ/);
    assert.ok(byAttr(s.node, 'data-question-id', 'q_f1e8e9c1').length >= 1,
      'восстановленный вопрос виден владельцу');
  } finally { uninstallFakeDom(); }
});

test('блокировка карточки: «Да, удалять» → comment + unblock штатным путём', async () => {
  const detail = {
    ...LIVE_LIKE, decisions: [], approvals: [], next_steps: [], limits: [], needs_you_items: [],
    needs_you_count: { questions: 0, decisions: 0, approvals: 0, steps: 0, blocked: 1, total: 1 },
  };
  const s = stand(detail);
  try {
    const blocked = byAttr(s.node, 'data-wait-kind', 'blocked')[0];
    const yes = byAttr(blocked, 'data-action', 'wait-blocked-yes')[0];
    assert.match(textOf(yes), /Да, удалять/);
    click(yes);
    await tick(5);
    assert.equal(s.posted.length, 2);
    assert.deepEqual(s.posted[0], { path: '/api/requests/t_fix00001/actions',
      body: { action: 'comment', task_id: 't_28e34b3b', text: 'Да, удалять' } });
    assert.deepEqual(s.posted[1], { path: '/api/requests/t_fix00001/actions',
      body: { action: 'unblock', task_id: 't_28e34b3b', text: 'Да, удалять' } });

    s.posted.length = 0;
    click(byAttr(blocked, 'data-action', 'wait-blocked-no')[0]);
    await tick(5);
    assert.equal(s.posted[0].body.action, 'comment');
    assert.equal(s.posted[0].body.text, 'Нет');
    assert.equal(s.posted[1].body.action, 'unblock');

    s.posted.length = 0;
    const ta = byClass(blocked, 'w38-need__input')[0];
    ta.value = 'Удаляй только 10 влитых, остальные не трогай';
    click(byAttr(blocked, 'data-action', 'wait-blocked-custom')[0]);
    await tick(5);
    assert.equal(s.posted.length, 2);
    assert.equal(s.posted[0].body.action, 'comment');
    assert.equal(s.posted[0].body.text, 'Удаляй только 10 влитых, остальные не трогай');
    assert.equal(s.posted[1].body.action, 'unblock');
    assert.equal(s.posted[1].body.task_id, 't_28e34b3b');
  } finally { uninstallFakeDom(); }
});

test('решение, шаг и разрешение: рабочие кнопки шлют действия', async () => {
  const s = stand(LIVE_LIKE);
  try {
    const dec = byAttr(s.node, 'data-wait-kind', 'decision')[0];
    click(byAttr(dec, 'data-action', 'wait-decision-accept')[0]);
    await tick(5);
    assert.deepEqual(s.posted[0].body, { action: 'decision', decision_id: 'd_prop', decision: 'accept' });

    s.posted.length = 0;
    const step = byAttr(s.node, 'data-wait-kind', 'step')[0];
    click(byAttr(step, 'data-action', 'wait-step-agree')[0]);
    await tick(5);
    assert.deepEqual(s.posted[0].body, { action: 'step_agree', step_id: 'ns_1' });

    s.posted.length = 0;
    click(byAttr(step, 'data-action', 'wait-step-dismiss')[0]);
    await tick(5);
    assert.deepEqual(s.posted[0].body, { action: 'dismiss', target: { kind: 'step', id: 'ns_1' } });

    s.posted.length = 0;
    const appr = byAttr(s.node, 'data-wait-kind', 'approval')[0];
    click(byAttr(appr, 'data-action', 'wait-approval-once')[0]);
    await tick(5);
    assert.deepEqual(s.posted[0].body, { action: 'approval', approval_id: 'ap_1', decision: 'once' });
  } finally { uninstallFakeDom(); }
});

test('ручное «Не актуально» у вопроса: предупреждение «Карточка всё ещё ждёт»', async () => {
  const detail = {
    id: 't_fix00002', room: 'razrabotka',
    questions_open: [{
      id: 'q_blk', blocking: false, text: 'Удалить 10 влитых worktree по списку из карточки t_28e34b3b?',
      why: 'Без «да» не удаляю.', from: 'default', source: 'card', options: [], linked: [],
      asks_count: 1, clear: true, clear_issues: [],
      blocked_card: { id: 't_28e34b3b', title: 'Уборка влитых worktree' },
    }],
    questions_closed_auto: [], needs_you_count: { questions: 1, total: 1 },
  };
  installFakeDom();
  patchDom();
  const posted = [];
  const toasts = [];
  try {
    const node = buildQuestionsBlock(detail, {
      requestId: detail.id, roomId: 'razrabotka',
      api: { async post(path, body) { posted.push({ path, body }); return { ok: true, warning: 'Карточка всё ещё ждёт: «Уборка влитых worktree» (t_28e34b3b).' }; } },
      toast: (m, k) => toasts.push({ m, k }),
      refresh: async () => {},
      keepValues: new Map(),
    });
    assert.match(textOf(node), /Карточка всё ещё ждёт: Уборка влитых worktree/);
    click(byAttr(node, 'data-action', 'question-stale')[0]);
    await tick(5);
    assert.deepEqual(posted[0].body, { action: 'dismiss', target: { kind: 'question', id: 'q_blk' } });
    assert.ok(toasts.some((x) => x.k === 'warn' && /Карточка всё ещё ждёт/.test(x.m)));
  } finally { uninstallFakeDom(); }
});

test('клик по бейджу раскрывает блок «Вопросы и одобрения»; чистые помощники', () => {
  installFakeDom();
  patchDom();
  try {
    const sec = createSection({ key: 'w38-top', requestId: 't_42', id: 'questions',
      title: 'Вопросы и одобрения: 1', defaultOpen: true, content: () => document.createElement('p') });
    sec.collapse();
    assert.equal(sec.isOpen(), false);
    const opened = openSection('t_42', 'w38-top');
    assert.ok(opened);
    assert.equal(sec.isOpen(), true, 'клик по бейджу раскрывает блок');
    sec.destroy();

    const scrolled = [];
    const fakeEl = new FakeElement('section');
    const root = { getElementById: (id) => (id === 'questions' ? fakeEl : null) };
    fakeEl.scrollIntoView = (opts) => scrolled.push(opts);
    assert.equal(revealWaitingBlock('t_missing', root), fakeEl);
    assert.equal(scrolled.length, 1);
    assert.ok(fakeEl.classList.contains('w38-flash'));
  } finally { uninstallFakeDom(); }

  assert.deepEqual(cardAnswerPosts('t_1', 'Да, удалять'), [
    { action: 'comment', task_id: 't_1', text: 'Да, удалять' },
    { action: 'unblock', task_id: 't_1', text: 'Да, удалять' },
  ]);
  assert.deepEqual(cardAnswerPosts('', 'x'), []);
  assert.equal(blockedYesLabel({ title: 'Уборка', instruction: 'удалить worktree' }), 'Да, удалять');
  assert.equal(blockedYesLabel({ title: 'Окно UAC', instruction: 'нажмите да' }), 'Да');
  assert.equal(waitingCountAll({ accepted: true, needs_you_count: { total: 5 } }), 0);
});
