/**
 * w39-supervision.test.mjs — 1.16.0: «Надзор руководителя» и вёрстка блока
 * «Вопросы и одобрения» (без браузера, нейтральные фикстуры).
 *
 *   node --test tests/w39-supervision.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { installFakeDom, uninstallFakeDom, FakeElement, FakeText } from './fake-dom.mjs';
import {
  supervisionModel, supervisionRestoreBody, buildSupervisionBlock,
} from '../web/js/views/w39-supervision.js';
import {
  buildQuestionsBlock, appendClean, explainLinesOf, textValue,
} from '../web/js/views/w38-questions.js';

function patchDom() {
  installFakeDom();
  // Нативный append в браузере превращает null/undefined в строку — повторяем,
  // чтобы тест ловил «null» в DOM так же, как живой Chromium.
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
const click = (el) => el.dispatch('click', { type: 'click', target: el, preventDefault() {}, stopPropagation() {} });

const SUP_DETAIL = {
  id: 't_w39root', room: 'cafe', title: 'Меню кофейни',
  supervision: {
    enabled: true, active: true, badge: 'надзор работает', badge_tone: 'ok',
    self_heal: true, text: '',
    items: [{
      card_id: 't_w39card', title: 'Рецептура кофе', assignee: 'laundry-ops',
      cause: 'missing_skill', cause_label: 'нет навыка',
      reason: 'у исполнителя нет нужного навыка: sdlc-review',
      action: 'copy_skill', action_label: 'навык скопирован, перезапуск',
      result: 'скопирован навык sdlc-review; перезапуск: Разблокировано: 1.',
      waiting: '', attempts: 1, card: '', at: 1797000000,
    }],
    closed: [{
      key: 'card:t_w39serv', kind: 'card', id: 't_w39serv', text: 'Заглушка initial_status',
      label: 'закрыто надзором: неактуальная карточка без решения',
      actions: [{ id: 'supervision_restore', label: 'Вернуть' }],
    }],
    summary: { noticed: 1, did: 1, result: 'скопирован навык sdlc-review', waiting: '' },
    stale_after_s: 900, now: 1797000000,
  },
};

test('надзор: модель, бейдж, что заметил / сделал / ждёт, закрытое с «Вернуть»', async () => {
  patchDom();
  try {
    const model = supervisionModel(SUP_DETAIL);
    assert.equal(model.present, true);
    assert.equal(model.active, true);
    assert.equal(model.badge, 'надзор работает');
    assert.equal(model.items[0].cause, 'missing_skill');
    assert.equal(model.items[0].cause_label, 'нет навыка');
    assert.equal(model.closed.length, 1);
    assert.deepEqual(supervisionRestoreBody(model.closed[0]),
      { action: 'supervision_restore', kind: 'card', id: 't_w39serv' });

    const calls = [];
    const el = buildSupervisionBlock(SUP_DETAIL, {
      requestId: 't_w39root',
      api: { post: async (path, body) => { calls.push([path, body]); return { ok: true }; } },
      toast: () => {},
      refresh: async () => {},
    });
    const text = textOf(el);
    assert.match(text, /надзор работает/);
    assert.match(text, /Причина: у исполнителя нет нужного навыка/);
    assert.match(text, /Что сделал: навык скопирован, перезапуск/);
    assert.match(text, /закрыто надзором/);
    assert.doesNotMatch(text, /\bnull\b|undefined/);
    const restore = byAttr(el, 'data-action', 'supervision_restore')[0];
    assert.ok(restore);
    click(restore);
    await new Promise((r) => setTimeout(r, 5));
    assert.deepEqual(calls[0], ['/api/requests/t_w39root/actions',
      { action: 'supervision_restore', kind: 'card', id: 't_w39serv' }]);
  } finally {
    uninstallFakeDom();
  }
});

test('надзор выключен (закрытая задача) — бейдж и пустой список', () => {
  const off = {
    id: 't_closed',
    supervision: { enabled: true, active: false, badge: 'надзор выключен', badge_tone: 'muted',
      text: 'Задача в «На проверке/Готово/Архиве» — надзор не работает.', items: [], closed: [],
      summary: { noticed: 0, did: 0, result: '', waiting: '' } },
  };
  const model = supervisionModel(off);
  assert.equal(model.active, false);
  assert.equal(model.badge, 'надзор выключен');
  assert.equal(model.items.length, 0);
  patchDom();
  try {
    const el = buildSupervisionBlock(off, { requestId: 't_closed' });
    assert.match(textOf(el), /надзор выключен/);
    assert.match(textOf(el), /надзор не работает/);
  } finally {
    uninstallFakeDom();
  }
});

const QUESTIONS_DETAIL = {
  id: 't_w39q', room: 'cafe', title: 'Меню кофейни',
  questions_open: [
    { id: 'q1', text: 'Какой сорт кофе закупать?', why: 'От этого зависит цена.', blocking: true,
      from: 'team-director', asked_at: 1796001800, source: 'card',
      options: [{ id: 'o1', label: 'Арабика', recommended: true, consequence: 'Дороже, но вкуснее' },
        { id: 'o2', label: 'Робуста', recommended: false, consequence: 'Дешевле' }],
      recommendation: 'Арабика', proposed_answers: null },
    { id: 'q2', text: 'Кто отвечает за витрину?', why: null, context: null, blocking: false,
      source: 'candidate', options: null, proposed_answers: null, clear_issues: null },
  ],
  next_steps: [
    { id: 'ns_1', text: 'Заказать витрину', state: 'open', why: null, consequence: null,
      explain: null },
    { id: 'ns_2', text: 'Согласовать поставщика', state: 'open', why: 'Нужен надёжный поставщик.',
      consequence: 'Согласиться — запустим закупку; если нет — вернёмся к выбору.',
      explain: { what: 'Согласовать поставщика', why: 'Нужен надёжный поставщик.',
        consequence: 'Согласиться — запустим закупку; если нет — вернёмся к выбору.' } },
  ],
  decisions: [
    { id: 'd_1', text: 'Ставим кофемашину у входа', why: 'Рядом со входом.',
      consequence: 'Согласиться — поставим у входа; если нет — оставим на складе.',
      status: 'proposed', open: true,
      explain: { what: 'Ставим кофемашину у входа', why: 'Рядом со входом.',
        consequence: 'Согласиться — поставим у входа; если нет — оставим на складе.' } },
  ],
  blocked_waiting: [], limits: [], approvals: [], answers: {},
  needs_you_count: { questions: 2, decisions: 1, approvals: 0, steps: 2, blocked: 0, total: 5 },
};

test('вёрстка блока: подразделы, счётчики = числу видимых карточек, нет null/undefined', () => {
  patchDom();
  try {
    const el = buildQuestionsBlock(QUESTIONS_DETAIL, { requestId: 't_w39q' });
    const text = textOf(el);
    assert.doesNotMatch(text, /\bnull\b|undefined/);
    const sections = byClass(el, 'w38-sub--wait');
    assert.equal(sections.length, 2);
    for (const sec of sections) {
      const declared = Number(sec.getAttribute('data-wait-section-count'));
      const items = byClass(sec, 'w38-sub__items')[0];
      const cards = (items.childNodes || []).filter((n) => n.nodeType === 1);
      assert.equal(declared, cards.length);
      assert.match(textOf(sec), new RegExp('\\(' + declared + '\\)'));
    }
    // дубль-плашка в заголовке блока убрана: число одно — в заголовке.
    const header = byClass(el, 'sec__title')[0] || el;
    assert.match(textOf(header), /Вопросы и одобрения: 5/);
  } finally {
    uninstallFakeDom();
  }
});

test('три строки согласования: что предлагается / зачем / что будет', () => {
  const rows = explainLinesOf({ explain: {
    what: 'Согласовать поставщика', why: 'Нужен надёжный поставщик.',
    consequence: 'Согласиться — запустим закупку; если нет — вернёмся к выбору.',
  } });
  assert.equal(rows.length, 3);
  assert.deepEqual(rows.map((r) => r.key), ['what', 'why', 'consequence']);
  assert.ok(rows[0].label.includes('Что предлагается'));
  assert.equal(rows[1].label, 'Зачем');
  assert.ok(rows[2].label.includes('если согласиться'));
  // Пустые поля — строк нет (сервер такой пункт не показывает владельцу).
  assert.deepEqual(explainLinesOf({ explain: { what: 'Шаг', why: '', consequence: null } }), []);
  patchDom();
  try {
    const el = buildQuestionsBlock(QUESTIONS_DETAIL, { requestId: 't_w39q' });
    const explain = byClass(el, 'w38-explain');
    assert.equal(explain.length, 2, 'три строки у полного шага и решения; неполный шаг скрыт');
    for (const box of explain) {
      assert.equal(byClass(box, 'w38-explain__row').length, 3);
      assert.match(textOf(box), /Что предлагается/);
      assert.match(textOf(box), /Зачем/);
      assert.match(textOf(box), /если согласиться/);
    }
  } finally {
    uninstallFakeDom();
  }
});

test('«На ваше усмотрение» — отдельный вариант рядом со «Свой вариант»; «Не актуально» — в строке действий; подсказка над формой', () => {
  const detail = JSON.parse(JSON.stringify(QUESTIONS_DETAIL));
  detail.questions_open[0].suggest_close = { message_id: 'm1', excerpt: 'Берём арабику' };
  patchDom();
  try {
    const el = buildQuestionsBlock(detail, { requestId: 't_w39q' });
    const card = byAttr(el, 'data-question-id', 'q1')[0];
    assert.ok(card);
    // «На ваше усмотрение» — не внутри списка предложенных ответов, а отдельным вариантом.
    const options = byClass(card, 'w38-q__options')[0];
    assert.equal(byClass(options, 'w38-q__discretion').length, 0);
    const own = byClass(card, 'w38-q__own-variant')[0];
    assert.ok(own);
    assert.match(textOf(own), /Или отдельный вариант/);
    assert.match(textOf(own), /На ваше усмотрение, действуйте/);
    // «Не актуально» — компактная кнопка в одной строке действий с «Ответить».
    const form = byClass(card, 'w38-q__form')[0];
    const actions = byClass(form, 'w38-q__actions')[0];
    assert.ok(actions);
    const buttons = findAll(actions, (n) => n.tagName === 'button');
    assert.ok(buttons.some((b) => /Ответить/.test(textOf(b))));
    assert.ok(buttons.some((b) => /Не актуально/.test(textOf(b))));
    // Подсказка «Похоже, ответ уже дан» стоит ДО формы ответа.
    const children = card.childNodes.filter((n) => n.nodeType === 1);
    const sIdx = children.findIndex((n) => classes(n).includes('w38-q__suggest'));
    const fIdx = children.findIndex((n) => classes(n).includes('w38-q__form'));
    assert.ok(sIdx >= 0 && fIdx >= 0 && sIdx < fIdx, [sIdx, fIdx]);
  } finally {
    uninstallFakeDom();
  }
});

test('защитные функции текста и appendClean не пропускают null/undefined', () => {
  assert.equal(textValue(null), '');
  assert.equal(textValue(undefined), '');
  assert.equal(textValue('null'), '');
  assert.equal(textValue('ok'), 'ok');
  patchDom();
  try {
    const box = new FakeElement('div');
    appendClean(box, null, undefined, '', 'текст', null);
    assert.equal(textOf(box), 'текст');
  } finally {
    uninstallFakeDom();
  }
});
