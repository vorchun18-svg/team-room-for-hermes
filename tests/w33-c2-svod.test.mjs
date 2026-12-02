/**
 * w33-c2-svod.test.mjs — пакет C2 волны 33: свод-картина и обсуждение внутри свода.
 *
 * Проверяем поведение, а не разметку:
 *  - старая задача без `picture` → картины нет (`pictureOf` null) и плашка
 *    «Собрать картину» отправляет `picture_request`, а не молчит;
 *  - картина: блоки/решения/файлы по контракту K2, подписи из `labels`,
 *    клик по блоку отдаёт якорь {kind:'block', id, title} и подсвечивает блок;
 *  - обсуждение: «Отправить» = `svod_feedback` с якорем, пустое поле без вложений
 *    не отправляется, после отправки поле очищается;
 *  - повторное обновление с теми же данными не пересоздаёт корень блока.
 *
 * Запуск: node --test tests/w33-c2-svod.test.mjs
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { installFakeDom, FakeElement } from './fake-dom.mjs';

installFakeDom();

// Мини-DOM: то, чего нет в fake-dom.mjs (как в других тестах пакетов C).
if (typeof FakeElement.prototype.append !== 'function') {
  FakeElement.prototype.append = function append(...nodes) {
    for (const node of nodes.flat()) {
      if (node === null || node === undefined || node === false || node === true) continue;
      this.appendChild(node);
    }
    return this;
  };
}
if (typeof FakeElement.prototype.focus !== 'function') {
  FakeElement.prototype.focus = function focus() { this.__focused = true; };
}
if (typeof FakeElement.prototype.scrollIntoView !== 'function') {
  FakeElement.prototype.scrollIntoView = function scrollIntoView() {};
}

/** Один простой селектор: `.класс`, `[attr="v"]` или тег. */
function matchOne(node, sel) {
  if (!node || node.nodeType !== 1) return false;
  const s = String(sel).trim();
  if (s.startsWith('.')) return node.classList.contains(s.slice(1));
  if (s.startsWith('[')) {
    const m = /^\[([\w-]+)(?:="([^"]*)")?\]$/.exec(s);
    if (!m) return false;
    if (!node.hasAttribute(m[1])) return false;
    return m[2] === undefined || node.getAttribute(m[1]) === m[2];
  }
  return String(node.tagName || '').toLowerCase() === s.toLowerCase();
}

/** Все потомки, подходящие под простой селектор. */
function findAll(root, sel) {
  const out = [];
  const walk = (node) => {
    for (const child of node.childNodes || []) {
      if (child.nodeType !== 1) continue;
      if (matchOne(child, sel)) out.push(child);
      walk(child);
    }
  };
  walk(root);
  return out;
}

const { h } = await import('../web/js/util.js');
const { pictureOf, buildPicture, buildPictureEmpty, anchorWord } =
  await import('../web/js/views/svod-picture.js');
const { createDiscuss } = await import('../web/js/views/svod-discuss.js');

const DETAIL = {
  id: 't_w33c201',
  room: 'cafe',
  picture: {
    present: true,
    version: 3,
    result_kind: 'strategy',
    labels: { block: 'направление', blocks: 'направления' },
    headline: 'Склад и доставка идут по одному календарю',
    summary_md: 'Короткая картина: **два склада**, один диспетчер.',
    blocks: [
      { id: 'b1', title: 'Приём заявок', function: 'Заявки в один список', status: 'done', links: [] },
      { id: 'b2', title: 'Склад', function: 'Остатки раз в сутки', status: 'partial', links: [] },
      { id: 'b3', title: 'Ночная смена', function: 'Решение не принято', status: 'open', links: [] },
    ],
    edges: [{ from: 'b1', to: 'b2', label: 'сверка' }, { from: 'b1', to: 'b3' }],
    decisions: [{ id: 'd1', text: 'Один диспетчер на два направления' }],
    key_files: [
      { title: 'Календарь', path: 'data/plan/kalendar.md', kind: 'file', clean: true, issues: [] },
      { title: 'Схема', path: 'data/plan/shema.md', kind: 'file', clean: false,
        issues: ['в файле есть ход обсуждения'] },
    ],
    limits: { blocks_max: 24, key_files_max: 5, decisions_max: 12 },
    source: 'lead',
  },
  svod_feedback: {
    open: true,
    items: [
      { id: 'f2', at: 0, text: 'Уточните ночную смену', anchor: null, svod_version: 3,
        status: 'sent', answered_in: null },
      { id: 'f1', at: 0, text: 'Чья смена открывает день', anchor: null, svod_version: 2,
        status: 'answered', answered_in: 3 },
    ],
  },
};

const OLD = { id: 't_w33old1', room: 'cafe', synthesis: { state: 'ready', text_md: 'старый свод' } };

test('старая задача: картины нет, плашка «Собрать картину» отправляет picture_request', async () => {
  assert.equal(pictureOf(OLD), null, 'без picture картина не выдумывается');
  assert.equal(buildPicture({ detail: OLD }), null, 'блок картины не строится');

  const sent = [];
  const strip = buildPictureEmpty({
    ctx: { toast: () => {} }, rid: 't_w33old1', detail: OLD,
    onRequest: async () => { sent.push('picture_request'); },
  });
  const btn = findAll(strip, '[data-action="picture-request"]')[0];
  assert.ok(btn, 'кнопка «Собрать картину» есть');
  btn.dispatch('click');
  await new Promise((r) => setTimeout(r, 0));
  assert.deepEqual(sent, ['picture_request'], 'уходит просьба собрать картину');

  // Картина есть — плашки нет (не предлагаем собрать уже собранное).
  assert.equal(buildPictureEmpty({ ctx: {}, rid: 'x', detail: DETAIL }), null);
});

test('картина: блоки, решения, файлы и подписи из labels (K2)', () => {
  const pic = pictureOf(DETAIL);
  assert.equal(pic.version, 3);
  assert.equal(pic.labels.block, 'направление');
  assert.equal(pic.blocks.length, 3);
  assert.equal(pic.decisions.length, 1);
  assert.equal(pic.files.length, 2);

  const picked = [];
  const view = buildPicture({ detail: DETAIL, onAnchor: (a) => picked.push(a) });
  const el = view.element;
  assert.match(el.textContent, /Склад и доставка идут по одному календарю/);
  assert.match(el.textContent, /Один диспетчер на два направления/);
  const files = findAll(el, '.svod-pic__file');
  assert.equal(files.length, 2, 'главные файлы — кнопками');
  const dirty = findAll(el, '.svod-pic__dirty');
  assert.equal(dirty.length, 1, 'значок «ход обсуждения» только у грязного файла');

  const block = findAll(el, '.svod-pic__block')[2];
  block.dispatch('click');
  assert.deepEqual(picked, [{ kind: 'block', id: 'b3', title: 'Ночная смена' }]);
  view.mark(picked[0]);
  assert.ok(block.classList.contains('is-picked'), 'выбранный блок подсвечен');
  view.mark(null);
  assert.ok(!block.classList.contains('is-picked'));
});

test('якорь по-русски: «к направлению», «к файлу», «к решению»', () => {
  assert.equal(anchorWord('block', 'Склад', { block: 'направление' }), 'к направлению «Склад»');
  assert.equal(anchorWord('block', 'Склад', { block: 'блок' }), 'к блоку «Склад»');
  assert.equal(anchorWord('file', 'Схема'), 'к файлу «Схема»');
  assert.equal(anchorWord('decision', 'Срок'), 'к решению «Срок»');
});

test('обновление с теми же данными не пересоздаёт корень картины', () => {
  const view = buildPicture({ detail: DETAIL, onAnchor: () => {} });
  const root = view.element;
  const first = findAll(root, '.svod-pic__block')[0];
  view.update(DETAIL);
  assert.equal(findAll(root, '.svod-pic__block')[0], first, 'узел тот же');
  const changed = JSON.parse(JSON.stringify(DETAIL));
  changed.picture.version = 4;
  changed.picture.blocks[0].title = 'Приём заявок и звонков';
  view.update(changed);
  assert.match(root.textContent, /Приём заявок и звонков/, 'новые данные показаны');
});

test('обсуждение: «Отправить» уходит с якорем, пустое — нет, после отправки поле пустое', async () => {
  const posts = [];
  const api = { post: async (url, body) => { posts.push({ url, body }); return { message: 'ok' }; } };
  const view = createDiscuss({
    ctx: { api, toast: () => {} }, rid: 't_w33c201', detail: DETAIL,
    refresh: async () => {},
  });
  const ta = findAll(view.element, 'textarea')[0];
  const send = findAll(view.element, '[data-action="svod-feedback"]')[0];
  assert.ok(ta && send, 'поле и «Отправить» на месте');

  send.dispatch('click');
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(posts.length, 0, 'пустое замечание не отправляется');

  view.setAnchor({ kind: 'block', id: 'b3', title: 'Ночная смена' });
  assert.match(view.element.textContent, /к направлению «Ночная смена»/, 'чип якоря виден');

  ta.value = 'Покажите ночную смену отдельным направлением';
  ta.dispatch('input');
  send.dispatch('click');
  await new Promise((r) => setTimeout(r, 0));

  assert.equal(posts.length, 1, 'одно действие');
  assert.equal(posts[0].body.action, 'svod_feedback');
  assert.equal(posts[0].body.text, 'Покажите ночную смену отдельным направлением');
  assert.deepEqual(posts[0].body.anchor, { kind: 'block', id: 'b3', title: 'Ночная смена' });
  assert.equal(posts[0].body.intent, 'feedback');
  assert.equal(ta.value, '', 'поле очищено после отправки');
  assert.equal(view.getAnchor(), null, 'якорь снят');
});
