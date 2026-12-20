/**
 * w40-wave.test.mjs — волна 40 (1.18.0): описания по важности, режим «один пункт»,
 * блок опасного действия, пауза/пуск, полный расход (работа/фон/потери),
 * отсутствие полной перерисовки при опросе без изменений, статус обновления.
 *
 *   node --test tests/w40-wave.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { installFakeDom, FakeElement, FakeText } from './fake-dom.mjs';
import {
  levelOf, isDetailMode, itemLines, criticalNode, consentDisabled, buildOneItemPanel,
  detailButton, noteExpand, noteConsent, readCounters, safeText, USAGE_KEY,
} from '../web/js/views/w38-item-detail.js';
import { pauseInfo, pauseBadge, pauseButton, pauseBody } from '../web/js/views/root-pause.js';
import { spend3Model, buildUsageTable } from '../web/js/views/usage-table.js';
import { initStatusBanners, renderBanners } from '../web/js/shell-status.js';
import { health } from '../web/js/store.js';

function pick(obj, path) {
  return String(path || '').split('.').reduce((acc, key) => (acc && typeof acc === 'object' ? acc[key] : undefined), obj);
}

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
  P.querySelector = function querySelector(sel) {
    if (sel === 'textarea') {
      const walk = (n) => {
        for (const c of n.childNodes || []) {
          if (c.nodeType !== 1) continue;
          if (String(c.tagName).toLowerCase() === 'textarea') return c;
          const hit = walk(c);
          if (hit) return hit;
        }
        return null;
      };
      return walk(this);
    }
    return null;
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
const byAttr = (root, name, value) => findAll(root, (n) => n.getAttribute && n.getAttribute(name) === value);
const byClass = (root, cls) => findAll(root, (n) => String((n.getAttribute && n.getAttribute('class')) || '').split(/\s+/).includes(cls));
function textOf(node) {
  if (!node) return '';
  if (node.nodeType === 3) return String(node.data || '');
  return (node.childNodes || []).map(textOf).join('');
}
function fakeStorage() {
  const map = new Map();
  globalThis.localStorage = {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => { map.set(String(k), String(v)); },
    removeItem: (k) => map.delete(k),
  };
  return map;
}

const CRIT_ITEM = {
  id: 't_del1', kind: 'blocked', title: 'Удалить старую папку',
  text: 'рекурсивное удаление файлов C:/cafe/old-menu',
  importance: { level: 'critical', label: 'необратимое', why: 'удаление' },
  detail_mode: true,
  description_plain: {
    level: 'critical', detail_mode: true,
    lines: [
      { key: 'what', label: 'Что', text: 'рекурсивное удаление файлов' },
      { key: 'why', label: 'Зачем', text: 'меню устарело' },
      { key: 'consequence', label: 'Что будет', text: 'если согласиться — папка исчезнет' },
    ],
    details: { what: 'папка old-menu', source: 'из задачи', affected: ['old-menu'], checks: ['файлы проверены'] },
    options: [{ id: 'o1', label: 'Удалить', recommended: true }],
  },
  critical_plain: {
    what: 'папка «C:/cafe/old-menu» со всем содержимым: файлов 3, размер 2.0 КБ',
    why: 'меню устарело', saved: { ok: false, text: 'НЕ нашёл копии' },
    if_not: 'ничего не изменится: файлы останутся', reversible: false,
    reversible_text: 'нет, вернуть будет нельзя',
    label: 'копии не нашёл', consent_disabled: true, blocked: true,
    offer: 'сначала сохранить',
  },
  consent_disabled: true,
};
const IMPORTANT_ITEM = {
  id: 'q_imp1', kind: 'question', importance: { level: 'important', label: 'важное', why: 'деньги' },
  detail_mode: true,
  question: {
    id: 'q_imp1', text: 'Поднять цену на кофе?', why: 'растёт стоимость зерна',
    consequence: 'если согласиться — цена вырастет; если нет — останется прежней',
    importance: { level: 'important', label: 'важное', why: 'деньги' },
    detail_mode: true, options: [{ id: 'o1', label: 'Поднять', recommended: true }, { id: 'o2', label: 'Оставить' }],
  },
};
const MEDIUM_ITEM = {
  id: 's_med1', kind: 'step', importance: { level: 'medium', label: 'среднее', why: 'выбор' },
  detail_mode: false,
  title: 'Поправить оформление зала', why: 'чтобы гостям было удобнее',
  consequence: 'если согласиться — зал обновится; если нет — останется как был',
  lines: [
    { key: 'what', label: 'Что', text: 'Поправить оформление зала' },
    { key: 'why', label: 'Зачем', text: 'чтобы гостям было удобнее' },
    { key: 'consequence', label: 'Что будет', text: 'если согласиться — зал обновится' },
  ],
};

test('описания по важности: routine/medium без «Подробно», important/critical — с кнопкой', () => {
  patchDom();
  const routine = { id: 'r1', kind: 'step', importance: { level: 'routine' }, title: 'Слить ветку', lines: [{ key: 'why', label: 'Зачем', text: 'чтобы изменения попали в основную ветку' }] };
  assert.equal(levelOf(routine), 'routine');
  assert.equal(isDetailMode(routine), false);
  assert.equal(detailButton(routine, () => {}), null);
  assert.equal(isDetailMode(MEDIUM_ITEM), false);
  assert.equal(detailButton(MEDIUM_ITEM, () => {}), null);
  assert.equal(isDetailMode(IMPORTANT_ITEM), true);
  const btn = detailButton(IMPORTANT_ITEM, () => {});
  assert.ok(btn);
  assert.equal(textOf(btn), 'Подробно');
  assert.equal(isDetailMode(CRIT_ITEM), true);
  assert.ok(itemLines(IMPORTANT_ITEM).length >= 3);
  assert.equal(safeText(null), '');
  assert.equal(safeText(undefined), '');
});

test('опасное действие: «копии не нашёл» красным, согласие отключено, «сначала сохранить»', () => {
  patchDom();
  assert.equal(consentDisabled(CRIT_ITEM), true);
  const node = criticalNode(CRIT_ITEM);
  assert.ok(node);
  assert.equal(node.getAttribute('data-saved'), '0');
  assert.ok(/w38-crit--danger/.test(node.getAttribute('class')));
  const text = textOf(node);
  assert.match(text, /копии не нашёл/);
  assert.match(text, /Что именно:/);
  assert.match(text, /Сохранено ли:/);
  assert.match(text, /Обратимо ли:/);
  assert.match(text, /Сначала сохранить/);
  const savedItem = { ...CRIT_ITEM, critical_plain: { ...CRIT_ITEM.critical_plain, saved: { ok: true, text: 'сохранено в коммите abc123' }, consent_disabled: false, label: 'сохранено' }, consent_disabled: false };
  assert.equal(consentDisabled(savedItem), false);
  const okNode = criticalNode(savedItem);
  assert.equal(okNode.getAttribute('data-saved'), '1');
  assert.match(textOf(okNode), /сохранено в коммите/);
});

test('режим «один пункт»: не окно, а панель на всю ширину; кнопки и навигация', () => {
  patchDom();
  let back = 0; let next = 0; let prev = 0; let agree = 0; let disagree = 0;
  const panel = buildOneItemPanel(CRIT_ITEM, {
    index: 0, total: 2,
    onBack: () => { back += 1; }, onNext: () => { next += 1; }, onPrev: () => { prev += 1; },
    onAgree: () => { agree += 1; }, onDisagree: () => { disagree += 1; },
    onComment: () => {}, onDictate: () => {},
  });
  assert.equal(panel.getAttribute('role'), null, 'не модальное окно поверх страницы');
  assert.ok(byClass(panel, 'w38-one').length === 1);
  assert.match(textOf(panel), /Назад к списку/);
  assert.match(textOf(panel), /Предыдущий пункт/);
  assert.match(textOf(panel), /Следующий пункт/);
  assert.match(textOf(panel), /Согласен/);
  assert.match(textOf(panel), /Не согласен/);
  assert.match(textOf(panel), /Комментарий/);
  assert.match(textOf(panel), /Надиктовать/);
  const agreeBtn = byAttr(panel, 'data-action', 'one-agree')[0];
  assert.equal(agreeBtn.hasAttribute('disabled'), true, 'копии нет — согласие отключено');
  byAttr(panel, 'data-action', 'one-back')[0].dispatch('click', {});
  byAttr(panel, 'data-action', 'one-next')[0].dispatch('click', {});
  byAttr(panel, 'data-action', 'one-disagree')[0].dispatch('click', {});
  assert.equal(back, 1);
  assert.equal(next, 1);
  assert.equal(disagree, 0, 'отключённая кнопка не шлёт действие');
  const imp = buildOneItemPanel(IMPORTANT_ITEM, { index: 0, total: 1 });
  assert.equal(byAttr(imp, 'data-action', 'one-agree')[0].hasAttribute('disabled'), false);
  assert.ok(/w38-one__opt--rec/.test(textOf(imp)) || byClass(imp, 'w38-one__opt--rec').length > 0);
});

test('локальные счётчики использования: раскрытия и согласия без чтения < 2 с', () => {
  fakeStorage();
  const item = { id: 'q1', text: 'Вопрос' };
  noteExpand(item);
  noteExpand(item);
  noteConsent(item, 500);
  noteConsent(item, 3500);
  const c = readCounters();
  assert.equal(c.expands, 2);
  assert.equal(c.items.q1, 2);
  assert.equal(c.consents, 2);
  assert.equal(c.fastConsents, 1);
  assert.ok(globalThis.localStorage.getItem(USAGE_KEY));
});

test('Пауза / Пуск: одна кнопка, статус в шапке, действие уходит на сервер', async () => {
  patchDom();
  const running = { paused: { paused: false }, root_paused: false };
  const paused = { paused: { paused: true, at: 100, stopped: ['t_2'] }, root_paused: true };
  assert.equal(pauseInfo(running).label, 'Пауза');
  assert.equal(pauseInfo(paused).label, 'Пуск');
  assert.deepEqual(pauseBody(running), { action: 'pause_root' });
  assert.deepEqual(pauseBody(paused), { action: 'start_root' });
  assert.equal(pauseBadge(running), null);
  assert.match(textOf(pauseBadge(paused)), /Пауза/);
  const posted = [];
  const api = { post: async (url, body) => { posted.push([url, body]); return { ok: true, message: 'Задача на паузе' }; } };
  const btn = pauseButton(running, { api, rid: 't_0000cafe', refresh: async () => {}, toast: () => {} });
  assert.match(textOf(btn), /Пауза/);
  btn.dispatch('click', {});
  await new Promise((r) => setTimeout(r, 0));
  assert.deepEqual(posted[0], ['/api/requests/t_0000cafe/actions', { action: 'pause_root' }]);
  const btn2 = pauseButton(paused, { api, rid: 't_0000cafe' });
  assert.match(textOf(btn2), /Пуск/);
});

test('расход: «Всего», работа/фон/потери с долями, кнопка «Что тратит больше всего»', () => {
  patchDom();
  const usage = {
    total: { calls: 10, input_tokens: 1000, output_tokens: 500, cache_read_tokens: 0, cache_write_tokens: 0, cost_usd: 3 },
    by_model: [{ provider: 'p', model: 'm', label: 'm', calls: 10, input_tokens: 1000, output_tokens: 500, cache_read_tokens: 0, cache_write_tokens: 0, cost_usd: 3, share: 1 }],
    split3: {
      work: { tokens: 1000, cost_usd: 2, share: 0.5 },
      background: { tokens: 600, cost_usd: 0.8, share: 0.3 },
      losses: { tokens: 400, cost_usd: 0.2, share: 0.2 },
    },
    split3_total: { tokens: 2000, cost_usd: 3 },
    top_types: [
      { type: 'work', label: 'Исполнение', cards: 2, tokens: 1000, cost_usd: 2 },
      { type: 'svod', label: 'Обновление свода', cards: 1, tokens: 600, cost_usd: 0.8 },
    ],
    levels: { room: { total: { tokens: 5000, cost_usd: 7 } }, board: { total: { tokens: 9000, cost_usd: 12 } } },
  };
  const model = spend3Model(usage);
  assert.equal(model.rows.length, 3);
  assert.equal(model.rows[0].label, 'Работа');
  assert.equal(textOf(buildUsageTable({ usage, wrongModel: { count: 0, items: [] }, rid: 't_1' })),
    textOf(buildUsageTable({ usage, wrongModel: { count: 0, items: [] }, rid: 't_1' })));
  const node = buildUsageTable({ usage, wrongModel: { count: 0, items: [] }, rid: 't_1' });
  const txt = textOf(node);
  assert.match(txt, /Всего: 2 000 токенов/);
  assert.match(txt, /Работа/);
  assert.match(txt, /Фон/);
  assert.match(txt, /Потери/);
  assert.match(txt, /50 %/);
  assert.match(txt, /Что тратит больше всего/);
  assert.match(txt, /комната: 5 000 ток\./);
  assert.match(txt, /вся доска: 9 000 ток\./);
});

test('опрос без изменений не пересоздаёт DOM (мерцание): баннеры и движок', () => {
  fakeStorage();
  const doc = installFakeDom();
  const host = new FakeElement('div');
  host.setAttribute('id', 'banners');
  doc.querySelector = (sel) => (sel === '#banners' ? host : null);
  initStatusBanners({ pick, toast: () => {}, retry: () => {}, retryHealth: () => {} });
  health.set({ loading: false, ok: true, error: null, data: { ok: true, dispatcher: { state: 'running' },
    deploy_quiet: { waiting: true, minutes: 5, text: 'Обновление ждёт тишины: 5 мин' } } });
  renderBanners();
  const first = host.childNodes[0];
  assert.ok(first, 'баннер есть');
  assert.match(textOf(host), /Обновление ждёт тишины: 5 мин/);
  renderBanners(); // те же данные — DOM не трогаем
  assert.equal(host.childNodes[0], first, 'тот же узел, перерисовки нет');
  health.set({ data: { ok: true, dispatcher: { state: 'running' },
    deploy_quiet: { waiting: true, minutes: 4, text: 'Обновление ждёт тишины: 4 мин' } } });
  renderBanners();
  assert.notEqual(host.childNodes[0], first, 'изменилось время — баннер обновился');
  assert.match(textOf(host), /4 мин/);
});
