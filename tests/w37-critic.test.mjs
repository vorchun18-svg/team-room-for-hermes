/**
 * w37-critic.test.mjs — волна 37, критик: тесты на НАЙДЕННЫЕ дефекты.
 *
 * Каждый блок — это дефект, который был в коде до правки:
 *   1) P1: выбранная версия, которой уже нет в истории, ломала строку версий
 *      («версия 3 из 4», окно на последней, ни один чип не активен);
 *   2) P1: подпись «версия N из M» показывала НОМЕР версии, а не порядковый —
 *      при пропусках в истории выходило «версия 5 из 4»;
 *   3) P1: дубли версий в истории давали два одинаковых чипа;
 *   4) P2: сырой акцент хозяина (светлый, #2ea043) стоял цветом ТЕКСТА в
 *      полутора десятках правил — 3,4:1, ниже AA; текст обязан брать читаемую
 *      производную (--accent-strong), заливки — сырой акцент;
 *   5) P2: плашки вердикта в блоке расхода красились полупрозрачными -soft-
 *      токенами, поэтому на зелёной заливке были другого тона (та же ступенька);
 *   6) P2: sanitizeFontStack пропускал «123» и «inherit» — это не гарнитуры;
 *   7) P3: при готовой модели шапки без свободных мест рисовалась кромка 4 px —
 *      поверх кнопок шапки; модель, сообщившая «шапки нет», не забывалась;
 *   8) P3: сообщением о шапке мог управлять любой фрейм окна, не только гость.
 *
 *   node --test tests/w37-critic.test.mjs
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdirSync, readFileSync, writeFileSync, readdirSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import path from 'node:path';
import os from 'node:os';
import { dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

import { installFakeDom, FakeElement } from './fake-dom.mjs';

installFakeDom();

const ROOT = path.join(dirname(fileURLToPath(import.meta.url)), '..');
const read = (rel) => readFileSync(path.join(ROOT, rel), 'utf8');

/* ── мини-DOM для разметки строки версий (как в w37-svod-vers.test.mjs) ──── */
const PROTO = FakeElement.prototype;
const findAll = (root, pred) => {
  const out = [];
  const walk = (node) => {
    if (!node || typeof node !== 'object') return;
    if (node.nodeType === 1 && pred(node)) out.push(node);
    for (const child of node.childNodes || []) walk(child);
  };
  walk(root);
  return out;
};
const classesOf = (node) => String((node && node.getAttribute && node.getAttribute('class')) || '').split(/\s+/);
if (typeof PROTO.querySelectorAll !== 'function') {
  PROTO.querySelectorAll = function querySelectorAll(selector) {
    const parts = String(selector).trim().split(/\s+/);
    const last = parts[parts.length - 1];
    const attr = /^\[([\w-]+)(?:="([^"]*)")?\]$/.exec(last);
    return findAll(this, (node) => {
      if (attr) {
        const value = node.getAttribute ? node.getAttribute(attr[1]) : null;
        if (value === null || value === undefined) return false;
        return attr[2] === undefined ? true : String(value) === attr[2];
      }
      if (last.startsWith('.')) return classesOf(node).includes(last.slice(1));
      return String(node.localName || '').toLowerCase() === last.toLowerCase();
    });
  };
}
if (typeof PROTO.querySelector !== 'function') {
  PROTO.querySelector = function querySelector(selector) {
    const list = this.querySelectorAll(selector);
    return list.length ? list[0] : null;
  };
}
if (typeof PROTO.click !== 'function') {
  PROTO.click = function click() { if (typeof this.dispatch === 'function') this.dispatch('click'); };
}
const byClass = (root, cls) => findAll(root, (n) => classesOf(n).includes(cls));
const textOf = (node) => {
  if (!node) return '';
  if (node.nodeType === 3) return String(node.data || '');
  return (node.childNodes || []).map(textOf).join('');
};

const svod = await import('../web/js/shell-svod-bar.js');
const bridge = await import('../web/js/theme-bridge.js');

const detailOf = (versions) => ({
  id: 't_7a30b1c9',
  synthesis: {
    state: 'ready',
    version: versions.length ? versions[versions.length - 1] : 0,
    text_md: 'Свод',
    history: versions.map((v) => ({ version: v, text_md: 'Свод ' + v })),
  },
});

/* ── 1. P1: выбранной версии нет в истории ──────────────────────────────── */

test('P1: выбор, которого нет в истории, не показывается как версия', () => {
  const d = detailOf([1, 2, 4, 5]);
  assert.equal(svod.barCurrent(d, 3), 5, 'чужой номер — последняя версия, а не 3');
  assert.equal(svod.barCurrent(d, 4), 4, 'своя версия остаётся выбранной');
  assert.equal(svod.barCurrent(d, 0), 5);
  assert.equal(svod.barCurrent(d, 99), 5);
});

test('P1: подпись и активный чип согласованы при чужом выборе', () => {
  const d = detailOf([1, 2, 4, 5]);
  const current = svod.barCurrent(d, 3);
  const w = svod.versionWindow(svod.barVersions(d), current);
  assert.deepEqual(w.visible, [2, 4, 5]);
  assert.equal(w.current, 5, 'окно кончается на выбранной версии');
  assert.equal(w.posText, 'версия 4 из 4');

  const bar = svod.buildSvodBar({ getDetail: () => d, getVersion: () => 3, onVersion: () => {} });
  const vers = byClass(bar, 'req-bar__vers')[0];
  const active = byClass(vers, 'segmented__btn').filter((b) => b.getAttribute('aria-checked') === 'true'
    || b.getAttribute('aria-selected') === 'true'
    || classesOf(b).some((c) => /(^|--)on$|active|is-on|checked/.test(c)));
  assert.equal(textOf(byClass(vers, 'req-bar__vers-pos')[0]), 'версия 4 из 4');
  assert.ok(active.length >= 1, 'ни один чип не активен — выбранной версии на экране нет');
  assert.equal(textOf(active[active.length - 1]), 'v5');
});

/* ── 2. P1: номер версии против порядкового ─────────────────────────────── */

test('P1: при пропусках в истории «M» — количество, а не номер', () => {
  const w = svod.versionWindow([1, 2, 5, 9], 5);
  assert.deepEqual(w.visible, [1, 2, 5]);
  assert.equal(w.total, 4);
  assert.equal(w.posText, 'версия 3 из 4', '«версия 5 из 4» — бессмыслица');
  assert.equal(w.sideText, 'раньше: 0 / позже: 1');
});

/* ── 3. P1: дубли версий ─────────────────────────────────────────────────── */

test('P1: дубли в истории схлопываются, счётчики не врут', () => {
  const d = { synthesis: { state: 'ready', history: [{ version: 1 }, { version: 2 }, { version: 2 }, { version: 3 }] } };
  assert.deepEqual(svod.barVersions(d), [1, 2, 3]);
  const w = svod.versionWindow(svod.barVersions(d), 3);
  assert.equal(w.total, 3);
  assert.deepEqual(w.visible, [1, 2, 3]);
});

/* ── 4. P1: граничные случаи числа версий ──────────────────────────────── */

test('P1: 0 версий — панели нет, 1 версия — без строки версий', () => {
  assert.equal(svod.buildSvodBar({ getDetail: () => ({ synthesis: { state: 'none', history: [] } }) }), null);

  const one = svod.buildSvodBar({ getDetail: () => detailOf([1]), getVersion: () => 0, onVersion: () => {} });
  assert.ok(one, 'панель с одной версией есть');
  assert.equal(byClass(one, 'req-bar__vers').length, 0, 'листать нечего — строки версий нет');
  assert.equal(textOf(byClass(one, 'req-bar__label-text')[0]), 'Свод · v1');
});

test('P1: 2, 3 и 4 версии — окно и края кнопок', () => {
  for (const [count, visible] of [
    [2, [1, 2]],
    [3, [1, 2, 3]],
    [4, [2, 3, 4]],
  ]) {
    const versions = Array.from({ length: count }, (_, i) => i + 1);
    const bar = svod.buildSvodBar({
      getDetail: () => detailOf(versions), getVersion: () => 0, onVersion: () => {},
    });
    const vers = byClass(bar, 'req-bar__vers')[0];
    assert.deepEqual(byClass(vers, 'segmented__btn').map(textOf), visible.map((v) => 'v' + v), count + ' версий');
    assert.equal(textOf(byClass(vers, 'req-bar__vers-pos')[0]), 'версия ' + count + ' из ' + count);
    // Открыта последняя: «в начало» ведёт назад, а «вперёд»/«к последней» некуда.
    assert.equal(vers.querySelector('[data-vers="first"]').hasAttribute('disabled'), false, 'в начало');
    assert.equal(vers.querySelector('[data-vers="last"]').hasAttribute('disabled'), true, 'к последней');
    assert.equal(vers.querySelector('[data-vers="next"]').hasAttribute('disabled'), true, 'вперёд');
  }
  // А на первой версии выключены «в начало» и «назад».
  const bar = svod.buildSvodBar({ getDetail: () => detailOf([1, 2, 3]), getVersion: () => 1, onVersion: () => {} });
  const vers = byClass(bar, 'req-bar__vers')[0];
  assert.equal(vers.querySelector('[data-vers="first"]').hasAttribute('disabled'), true, 'в начало на первой');
  assert.equal(vers.querySelector('[data-vers="prev"]').hasAttribute('disabled'), true, 'назад на первой');
});

test('P1: открыта старая версия, пришла новая — выбор не прыгает', () => {
  const versions = Array.from({ length: 30 }, (_, i) => i + 1);
  const old = detailOf(versions);
  assert.equal(svod.barCurrent(old, 15), 15, 'человек смотрит 15-ю');
  const w = svod.versionWindow(svod.barVersions(old), svod.barCurrent(old, 15));
  assert.equal(w.current, 15);
  assert.ok(w.visible.includes(15), 'выбранная видна');

  const grown = detailOf(versions.concat(31));
  assert.equal(svod.barCurrent(grown, 15), 15, 'на смотритой версии человек и остаётся');
  assert.equal(svod.barCurrent(grown, 0), 31, 'а «последняя» — уже 31-я');
  assert.equal(svod.barLabel(grown), 'Свод · v31');
});

/* ── 5. P2: светлый акцент не становится цветом текста ─────────────────── */

test('P2: сырой акцент годится в заливку, но не в текст', () => {
  const white = bridge.parseColor('#ffffff');
  const accent = bridge.parseColor('#2ea043');
  assert.ok(bridge.contrast(accent, white) < bridge.MIN_CONTRAST, 'предпосылка: сам акцент ниже AA на белом');

  const light = bridge.buildPalette({
    type: 'team-room:theme', scheme: 'light',
    tokens: { '--ui-accent': '#2ea043', '--ui-base': '#17171a', '--ui-bg-chrome': '#ffffff', '--ui-bg-editor': '#ffffff' },
  });
  for (const name of ['--link', '--accent-strong']) {
    const color = bridge.parseColor(light.vars[name]);
    assert.ok(color, name + ' обязан быть цветом');
    assert.ok(bridge.contrast(color, white) >= bridge.MIN_CONTRAST, name + ' ниже AA на белом');
  }

  const dark = bridge.buildPalette({
    type: 'team-room:theme', scheme: 'dark',
    tokens: { '--ui-accent': '#2ea043', '--ui-base': '#e7e7ea', '--ui-bg-chrome': '#17171a', '--ui-bg-editor': '#1d1d21' },
  });
  const darkBg = bridge.parseColor('#17171a');
  assert.ok(bridge.contrast(accent, darkBg) >= bridge.MIN_CONTRAST, 'на тёмном сырой акцент читаем');
  assert.ok(!('--link' in dark.vars), 'на тёмном производные не нужны');
});

test('P2: ни одно правило текста не берёт сырой --ui-accent', () => {
  const files = readdirSync(path.join(ROOT, 'web/css')).filter((f) => f.endsWith('.css'));
  const textAccent = /(?:^|[;{\s])color\s*:\s*var\(--ui-accent\)/;
  const iconRule = /codicon|__mark\b|__icon\b/;
  const bad = [];
  for (const file of files) {
    const css = read(`web/css/${file}`).replace(/\/\*[\s\S]*?\*\//g, '');
    for (const m of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
      const selector = m[1].replace(/\s+/g, ' ').trim();
      if (!textAccent.test(m[2])) continue;
      if (iconRule.test(selector)) continue;
      bad.push(file + ': ' + selector);
    }
  }
  assert.deepEqual(bad, [], 'текст берёт сырой акцент — при светлом акценте это ниже AA');
});

test('P2: плашки вердикта не просвечивают сквозь зелёную заливку', () => {
  const css = read('web/css/usage.css').replace(/\/\*[\s\S]*?\*\//g, '');
  const translucent = /transparent|--(?:ui-bg-(?:tertiary|quaternary)|(?:ok|warn|danger|info)-soft)\b/;
  for (const m of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const selector = m[1].replace(/\s+/g, ' ').trim();
    for (const fill of [...m[2].matchAll(/background(?:-color)?\s*:\s*([^;}]+)/g)].map((f) => f[1].trim())) {
      // Единственное законное место прозрачности — ячейки «Итого» в узкой
      // раскладке: заливку несёт строка, ячейки не должны класть её второй раз.
      if (fill === 'transparent' && /--total\s*>\s*(th|td)/.test(selector)) continue;
      assert.ok(!translucent.test(fill), 'полупрозрачная заливка (' + selector + '): ' + fill);
    }
  }
  // И каждая плашка вердикта красится плотным color-mix на карточке.
  for (const kind of ['wrong', 'restart_waste', 'label_only']) {
    const rule = new RegExp('\\.usage-tbl__verdict--' + kind + '\\s*\\{([^}]*)\\}');
    const body = rule.exec(css);
    assert.ok(body, 'нет правила плашки ' + kind);
    assert.match(body[1], /background:\s*color-mix\(/, 'плашка ' + kind + ' без color-mix');
    assert.match(body[1], /var\(--card\)/, 'плашка ' + kind + ' не сведена на карточку');
  }
});

/* ── 6. P2: шрифты — только имена семейств ─────────────────────────────── */

test('P2: sanitizeFontStack не принимает число и css-wide слово', () => {
  for (const value of ['123', '0', 'inherit', 'initial', 'unset', 'revert', 'Arial, inherit', '16px', '1.5rem']) {
    assert.equal(bridge.sanitizeFontStack(value), null, 'должно быть отклонено: ' + value);
  }
  // Настоящие стеки по-прежнему проходят.
  const real = "'Segoe UI', system-ui, sans-serif";
  assert.equal(bridge.sanitizeFontStack(real), real);
  assert.equal(bridge.sanitizeFontStack('-apple-system, BlinkMacSystemFont, sans-serif'),
    '-apple-system, BlinkMacSystemFont, sans-serif');
  assert.equal(bridge.sanitizeFontStack('ui-monospace, Menlo, monospace'), 'ui-monospace, Menlo, monospace');
});

/* ── 7. P3: слой перетаскивания (плагин без Electron) ──────────────────── */

const stubs = path.join(os.tmpdir(), 'teamroom-critic-' + process.pid);
mkdirSync(stubs, { recursive: true });
writeFileSync(path.join(stubs, 'sdk.mjs'),
  "export const ROUTES_AREA = 'routes'\nexport const SIDEBAR_NAV_AREA = 'sidebar.nav'\nexport const PALETTE_AREA = 'palette'\nexport const host = {}\n");
writeFileSync(path.join(stubs, 'react.mjs'),
  'export const useState = init => [typeof init === "function" ? init() : init, () => {}]\n'
  + 'export const useRef = init => ({ current: init })\n'
  + 'export const useEffect = () => {}\n'
  + 'export const useCallback = fn => fn\n');
writeFileSync(path.join(stubs, 'jsx.mjs'), 'export const jsx = () => null\nexport const jsxs = jsx\n');
const rewrittenPlugin = read('desktop-plugin/plugin.js')
  .replace(/from '@hermes\/plugin-sdk'/g, `from ${JSON.stringify(pathToFileURL(path.join(stubs, 'sdk.mjs')).href)}`)
  .replace(/from 'react\/jsx-runtime'/g, `from ${JSON.stringify(pathToFileURL(path.join(stubs, 'jsx.mjs')).href)}`)
  .replace(/from 'react'/g, `from ${JSON.stringify(pathToFileURL(path.join(stubs, 'react.mjs')).href)}`);
writeFileSync(path.join(stubs, 'plugin.js'), rewrittenPlugin);
writeFileSync(path.join(stubs, 'package.json'), '{"type":"module"}\n');
const plugin = await import(pathToFileURL(path.join(stubs, 'plugin.js')).href);

test('P3: кромка 4 px остаётся только пока модели шапки нет', () => {
  const before = plugin.dragRects({ end: 144, rects: [] });
  assert.equal(before.length, 1);
  assert.deepEqual(before[0], { left: 0, top: 0, right: 144, height: 4 });
  assert.equal(before[0].height, 4);

  // Модель есть, но всё занято кнопками: кромки нет — иначе она ляжет на кнопки.
  assert.deepEqual(plugin.dragRects({ end: 144, rects: [], model: true }), []);

  const rects = [{ left: 10, top: 6, width: 300, height: 26 }];
  assert.deepEqual(plugin.dragRects({ end: 144, rects, model: true }), rects);
  assert.deepEqual(plugin.dragRects(null), [{ left: 0, top: 0, right: 0, height: 4 }]);
});

test('P3: «шапки нет» забывает старую модель, мусор — нет', () => {
  const model = { rect: { x: 0, y: 0, w: 900, h: 52 }, holes: [] };
  const good = plugin.applyTopbarMessage(null, { type: 'team-room:topbar', ...model });
  assert.deepEqual(good.rect, model.rect);

  // Тот же тип, но шапка уже: страница сообщает «шапки сейчас нет» — забываем.
  assert.equal(plugin.applyTopbarMessage(good, { type: 'team-room:topbar', rect: { x: 0, y: 0, w: 10, h: 52 } }), null);

  // Чужой тип и null (webview ещё грузится) память не портят.
  assert.equal(plugin.applyTopbarMessage(good, { type: 'team-room:theme', tokens: {} }), good);
  assert.equal(plugin.applyTopbarMessage(good, null), good);

  // Путь <webview>: ответ {has, model} превращается в то же сообщение, и
  // «функция есть, шапки нет» действительно чистит модель (иначе полоса висела бы).
  assert.equal(plugin.guestTopbarMessage({ has: 0 }), null, 'старый гость — модель не трогаем');
  assert.equal(plugin.guestTopbarMessage(null), null);
  const absent = plugin.guestTopbarMessage({ has: 1, model: null });
  assert.equal(absent.type, 'team-room:topbar');
  assert.equal(plugin.applyTopbarMessage(good, absent), null, 'шапки нет — модель забыта');
  const present = plugin.guestTopbarMessage({ has: 1, model });
  assert.deepEqual(plugin.applyTopbarMessage(null, present).rect, model.rect);
});

test('P3: сообщение о шапке принимается только от своего гостя', () => {
  const owner = { name: 'iframe' };
  const node = { contentWindow: owner };
  assert.equal(plugin.isGuestMessage({ source: owner }, node), true);
  assert.equal(plugin.isGuestMessage({ source: { name: 'чужое окно' } }, node), false);
  assert.equal(plugin.isGuestMessage(null, node), false);
  // <webview>: своего contentWindow нет — путь другой, сообщение не ждём.
  assert.equal(plugin.isGuestMessage({ source: {} }, { contentWindow: null }), true);
  // Синтетическое сообщение без source (тесты, старый Electron) не отбрасываем.
  assert.equal(plugin.isGuestMessage({}, node), true);
});
