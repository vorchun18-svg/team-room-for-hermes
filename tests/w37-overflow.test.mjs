/**
 * w37-overflow.test.mjs — Д98 (волна 37): наплывы текста.
 *
 * Тест-гард на подтверждённые классы дефекта:
 *  - чип модели на карточке участника: текст режется многоточием, а не лезет
 *    в «Особенности (N)»; стили чипа подключены на экране «Команда» сразу;
 *  - «Возможности участников»: модель/профиль/причина переносятся;
 *  - настройки: строка значения не выходит за карточку, слова переносятся;
 *  - шапка раздела: действия переносятся внутри своей строки на узком виде;
 *  - крошка «К задачам» не сжимается и не вылезает;
 *  - кнопка «Задать» в «Будущих вопросах» не сжимается до обрезки текста.
 *
 * Запуск: node --test tests/w37-overflow.test.mjs
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

import { installFakeDom, FakeElement } from './fake-dom.mjs';

installFakeDom();

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const read = (rel) => readFileSync(join(ROOT, rel), 'utf8');
const CSS = (name) => read('web/css/' + name);

/* ── мини-DOM ───────────────────────────────────────────────────────────── */

const PROTO = FakeElement.prototype;
function findAll(root, pred) {
  const out = [];
  const walk = (node) => {
    if (!node || typeof node !== 'object') return;
    if (node.nodeType === 1 && pred(node)) out.push(node);
    for (const child of node.childNodes || []) walk(child);
  };
  walk(root);
  return out;
}
function classesOf(node) {
  return String((node && node.getAttribute && node.getAttribute('class')) || '').split(/\s+/);
}
if (typeof PROTO.querySelectorAll !== 'function') {
  PROTO.querySelectorAll = function querySelectorAll(selector) {
    const last = String(selector).trim().split(/\s+/).pop();
    if (last.startsWith('.')) return findAll(this, (n) => classesOf(n).includes(last.slice(1)));
    return findAll(this, (n) => String(n.localName || '').toLowerCase() === last.toLowerCase());
  };
}
function byClass(root, cls) {
  return findAll(root, (n) => classesOf(n).includes(cls));
}
function textOf(node) {
  if (!node) return '';
  if (node.nodeType === 3) return String(node.data || '');
  return (node.childNodes || []).map(textOf).join('');
}

/* ── 1. подтверждённый случай: чип модели на карточке участника ─────────── */

test('Д98: текст чипа модели — отдельный сжимаемый узел, а не голый текст', async () => {
  const { agentModelLine } = await import('../web/js/agent-model-ui.js');
  const line = agentModelLine({}, 'freight-dispatcher', {
    model_settings: {
      provider: 'oblako-a',
      model: 'anthropic/claude-haiku-5-5',
      reasoning: 'max',
      source: 'room',
    },
  }, { compact: true, onEdit: () => {} });
  const chip = byClass(line, 'agent-model__line-chip')[0];
  assert.ok(chip, 'чип модели есть');
  const inner = byClass(chip, 'agent-model__line-text')[0];
  assert.ok(inner, 'текст внутри чипа — отдельным узлом (иначе ellipsis не работает)');
  assert.match(textOf(inner), /claude-haiku-5-5/);
  assert.equal((chip.childNodes || []).filter((n) => n.nodeType === 3).length, 0,
    'голых текстовых узлов в кнопке-чипе нет');
  assert.match(String(chip.getAttribute('title')), /claude-haiku-5-5/, 'полный текст — в title');
  assert.match(String(chip.getAttribute('title')), /freight-dispatcher/);
});

test('Д98: экран «Команда» подключает стили чипа сразу', () => {
  const src = read('web/js/views/team.js');
  assert.match(src, /ensureCss\('css\/agent-model\.css'\)/,
    'agent-model.css нужен до открытия редактора модели: в нём overflow чипа');
});

test('Д98: CSS чипа режет длинную модель многоточием', () => {
  const css = CSS('agent-model.css');
  const block = /\.agent-model__line-chip\s*\{([^}]*)\}/.exec(css);
  assert.ok(block, 'правило .agent-model__line-chip');
  assert.match(block[1], /min-width:\s*0/);
  assert.match(block[1], /overflow:\s*hidden/);
  assert.match(block[1], /text-overflow:\s*ellipsis/);
  assert.match(block[1], /white-space:\s*nowrap/);
  const text = /\.agent-model__line-text\s*\{([^}]*)\}/.exec(css);
  assert.ok(text, 'правило .agent-model__line-text');
  assert.match(text[1], /min-width:\s*0/);
  assert.match(text[1], /overflow:\s*hidden/);
  assert.match(text[1], /text-overflow:\s*ellipsis/);

  const team = CSS('view-team.css');
  const meta = /\.tm-card__meta \.agent-model__line-chip\s*\{([^}]*)\}/.exec(team);
  assert.ok(meta, 'защита чипа продублирована в view-team.css');
  assert.match(meta[1], /overflow:\s*hidden/);
  assert.match(meta[1], /text-overflow:\s*ellipsis/);
});

/* ── 2. «Возможности участников» ─────────────────────────────────────────── */

test('Д98: возможности участников — перенос длинных модели, профиля и причины', () => {
  const css = CSS('w36-team.css');
  for (const [sel, why] of [
    ['.w36-caps__fact', 'модель и лимит'],
    ['.w36-caps__profile', 'профиль Hermes'],
    ['.w36-caps__reason', 'причина выключения'],
  ]) {
    const re = new RegExp(sel.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '\\s*\\{([^}]*)\\}');
    const m = re.exec(css);
    assert.ok(m, 'правило ' + sel);
    assert.match(m[1], /min-width:\s*0|overflow-wrap:\s*anywhere/, why + ': должен быть перенос или сжатие');
  }
  const row = /\.w36-caps__row\s*\{([^}]*)\}/.exec(css);
  assert.ok(row);
  assert.match(row[1], /min-width:\s*0/);
  assert.match(row[1], /overflow-wrap:\s*anywhere/);
});

/* ── 3. настройки: длинные значения ─────────────────────────────────────── */

test('Д98: строка настроек переносит длинное значение и складывается на 360', () => {
  const css = CSS('view-settings.css');
  const row = /\.set-row\s*\{([^}]*)\}/.exec(css);
  assert.ok(row);
  assert.match(row[1], /flex-wrap:\s*wrap/, 'строка может разложить подпись и значение');
  const value = /\.set-row__value\s*\{([^}]*)\}/.exec(css);
  assert.ok(value);
  assert.match(value[1], /min-width:\s*0/);
  assert.match(value[1], /overflow-wrap:\s*anywhere/, 'слово «заблокировано» должно переноситься');
  assert.match(css, /@media \(max-width: 560px\) \{[\s\S]*?\.set-row__label \{ flex: 0 0 100%/,
    'на узком экране подпись — своей строкой');
});

/* ── 4. шапка раздела ───────────────────────────────────────────────────── */

test('Д98: действия шапки раздела переносятся на узком виде', () => {
  const css = CSS('view-ui.css');
  assert.match(css, /@media \(max-width: 899px\) \{[\s\S]*?\.section-header__actions \{[^}]*flex-wrap:\s*wrap/);
  assert.match(css, /@media \(max-width: 560px\) \{[\s\S]*?\.section-header__actions \{ flex: 1 1 100%/);
});

/* ── 5. крошка задачи и кнопка «Задать» ─────────────────────────────────── */

test('Д98: крошка «К задачам» не сжимается и не выходит за шапку', () => {
  const css = CSS('view-request.css');
  const crumb = /\.req__crumb\s*\{([^}]*)\}/.exec(css);
  assert.ok(crumb);
  assert.match(crumb[1], /flex:\s*0 0 auto/);
  assert.match(crumb[1], /margin-left:\s*calc\(var\(--space-1\) \* -1\)/,
    'оптический сдвиг переехал на крошку — ссылка остаётся внутри');
  const link = /\.req__crumb a\s*\{([^}]*)\}/.exec(css);
  assert.ok(link);
  assert.doesNotMatch(link[1], /margin-left/, 'у ссылки больше нет отрицательного margin');
  assert.match(css, /\.req-future \.btn \{ flex: 0 0 auto; \}/,
    'кнопка «Задать» не сжимается до 32 px');
});

/* ── 6. строка версий свода (Д94) не вылезает ───────────────────────────── */

test('Д94/Д98: подпись версии сжимается, чипы не сжимаются', () => {
  const css = CSS('view-request.css');
  const pos = /\.req-bar__vers-pos\s*\{([^}]*)\}/.exec(css);
  assert.ok(pos);
  assert.match(pos[1], /white-space:\s*nowrap/);
  assert.match(pos[1], /text-overflow:\s*ellipsis/);
  assert.match(pos[1], /min-width:\s*0/);
  assert.match(css, /@container view \(max-width: 899px\) \{[\s\S]*?\.req-bar__vers \.segmented \{ flex: 0 0 auto; \}/);
});
