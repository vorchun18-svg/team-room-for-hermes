/**
 * w37-p2-theme.test.mjs — волна 37, пакет P2: шрифты хозяина (Д96) и один тон
 * блока расхода (Д95).
 *
 * Что доказываем:
 *   1) мост принимает только ИМЕНА СЕМЕЙСТВ и кегль; url()/var()/выражения,
 *      точки с запятой и мусор — в отказ, страница остаётся на своих токенах;
 *   2) от кегля хозяина пересчитывается вся шкала, а при 16 px (обычный) —
 *      ни одна переменная не трогается: в браузере и демо поведение прежнее;
 *   3) в CSS нет «своих» оттенков и второго тона заливки: акцентные производные
 *      считаются от --theme-primary, у «Итого» одна плотная заливка, у карточек
 *      блока одно скругление.
 *
 *   node --test tests/w37-p2-theme.test.mjs
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  sanitizeFontStack,
  parseBaseSize,
  typeScaleVars,
  buildPalette,
  applyMessage,
  parseColor,
  contrast,
  FONT_VARS,
  MAX_FONT_LENGTH,
  MAX_FONT_FAMILIES,
  MIN_CONTRAST,
  HOST_BASE_SIZE
} from '../web/js/theme-bridge.js';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..');
const read = (rel) => readFileSync(join(ROOT, rel), 'utf8');

/** Настоящие стеки Hermes 1.0.0 (styles.css: --dt-font-sans / --dt-font-mono). */
const HOST_SANS = "'Segoe WPC', 'Segoe UI', -apple-system, BlinkMacSystemFont, 'SF Pro Text', system-ui, sans-serif, 'Apple Color Emoji', 'Segoe UI Emoji', 'Segoe UI Symbol', 'Noto Color Emoji', emoji";
const HOST_MONO = "'JetBrains Mono', 'Cascadia Code', 'Cascadia Mono', 'DejaVu Sans Mono', 'Liberation Mono', 'Noto Sans Mono', 'Noto Mono', 'SF Mono', ui-monospace, Menlo, Consolas, monospace, 'Apple Color Emoji', 'Segoe UI Emoji', 'Segoe UI Symbol', 'Noto Color Emoji', emoji";

/* ─────────────────────────────────────────────── шрифты: проверка значений ── */

test('sanitizeFontStack принимает настоящие стеки Hermes', () => {
  assert.equal(sanitizeFontStack(HOST_SANS), HOST_SANS);
  assert.equal(sanitizeFontStack(HOST_MONO), HOST_MONO);
  assert.equal(sanitizeFontStack("  'Mona Sans', system-ui  "), "'Mona Sans', system-ui");
  assert.equal(sanitizeFontStack('JetBrains Mono, Consolas, monospace'), 'JetBrains Mono, Consolas, monospace');
  assert.equal(sanitizeFontStack('-apple-system, BlinkMacSystemFont, sans-serif'), '-apple-system, BlinkMacSystemFont, sans-serif');
});

test('sanitizeFontStack не пропускает выражения, url, var и мусор', () => {
  const junk = [
    'url(https://evil.example/x.woff)',
    'var(--dt-font-sans)',
    'expression(alert(1))',
    'javascript:alert(1)',
    'sans-serif; background: red',
    'sans-serif;background:url(http://evil)',
    "'a{b}'",
    "'a<b>'",
    "font: 14px 'X'",
    "'unclosed",
    "''",
    'a,,b',
    '   ',
    null,
    42,
    {},
    'x'.repeat(MAX_FONT_LENGTH + 1),
    Array.from({ length: MAX_FONT_FAMILIES + 1 }, (_, i) => 'f' + i).join(', ')
  ];
  for (const value of junk) {
    assert.equal(sanitizeFontStack(value), null, 'должно быть отклонено: ' + JSON.stringify(value));
  }
});

test('parseBaseSize понимает px/rem/% и держит разумные пределы', () => {
  assert.equal(parseBaseSize('1rem'), HOST_BASE_SIZE);
  assert.equal(parseBaseSize('16px'), 16);
  assert.equal(parseBaseSize(14), 14);
  assert.equal(parseBaseSize('18px'), 18);
  assert.equal(parseBaseSize('17.5px'), 17.5);
  for (const bad of ['9px', '40px', '0', '-2rem', 'big', '1vw', null, undefined, {}]) {
    assert.equal(parseBaseSize(bad), null, 'должно быть отклонено: ' + JSON.stringify(bad));
  }
});

test('шкала пересчитывается от кегля и молчит при обычных 16 px', () => {
  const plain = typeScaleVars(HOST_BASE_SIZE);
  assert.deepEqual(plain, {}, 'при 16 px ни одна переменная не меняется');

  const big = typeScaleVars(18);
  assert.equal(big['--text-sm'], '16px');
  assert.equal(big['--text-2xl'], '27px');

  // Пределы масштаба: 40 px не раздувает колонку, 8 px — не сжимает в ноль.
  assert.equal(typeScaleVars(40)['--text-sm'], typeScaleVars(22)['--text-sm']);
  assert.equal(typeScaleVars(8)['--text-sm'], typeScaleVars(12)['--text-sm']);
});

/* ─────────────────────────────────────────────── шрифты в палитре ─────────── */

const HOST = {
  type: 'team-room:theme',
  version: 2,
  scheme: 'light',
  radius: 12,
  tokens: { '--ui-accent': '#2ea043', '--ui-bg-chrome': '#ffffff' },
  fonts: { sans: HOST_SANS, mono: HOST_MONO, base: '18px' }
};

test('buildPalette кладёт шрифты хозяина в наши переменные', () => {
  const palette = buildPalette(HOST);
  assert.equal(palette.vars[FONT_VARS.sans], HOST_SANS);
  assert.equal(palette.vars[FONT_VARS.mono], HOST_MONO);
  assert.deepEqual(palette.fonts, { sans: HOST_SANS, mono: HOST_MONO, base: 18 });
  assert.equal(palette.vars['--text-sm'], '16px');
  assert.deepEqual(palette.rejected, []);
});

test('buildPalette: мусорные шрифты отклоняются, остальное применяется', () => {
  const palette = buildPalette({
    type: 'team-room:theme',
    scheme: 'light',
    radius: 10,
    tokens: { '--ui-accent': '#2ea043' },
    fonts: { sans: 'url(http://evil/x.woff)', mono: "'Segoe UI', system-ui", base: '99px' }
  });
  const names = palette.rejected.map((item) => item.name);
  assert.ok(names.includes('fonts.sans'));
  assert.ok(names.includes('fonts.base'));
  assert.ok(!(FONT_VARS.sans in palette.vars));
  assert.equal(palette.vars[FONT_VARS.mono], "'Segoe UI', system-ui");
  assert.equal(palette.fonts.base, undefined);
  assert.equal(palette.vars['--text-sm'], undefined, 'при неверном кегле шкалу не трогаем');
});

test('без шрифтов в сообщении мост ничего не меняет (браузер/демо)', () => {
  const palette = buildPalette({ type: 'team-room:theme', scheme: 'dark', tokens: {} });
  assert.deepEqual(palette.fonts, {});
  assert.ok(!(FONT_VARS.sans in palette.vars));
  assert.ok(!(FONT_VARS.mono in palette.vars));
  assert.equal(palette.vars['--text-sm'], undefined);
});

test('applyMessage пишет шрифты и кегль в документ', () => {
  const props = {};
  const root = {
    dataset: {},
    style: {
      setProperty(name, value) { props[name] = value; },
      getPropertyValue(name) { return props[name] || ''; }
    },
    removeAttribute() {}
  };
  const doc = {
    documentElement: root,
    body: { appendChild() {} },
    createElement: () => ({ style: {}, setAttribute() {}, appendChild() {} }),
    defaultView: { getComputedStyle: () => ({ color: '', backgroundColor: '' }) }
  };
  const result = applyMessage(HOST, doc);
  assert.equal(result.applied, true);
  assert.equal(props[FONT_VARS.sans], HOST_SANS);
  assert.equal(props[FONT_VARS.mono], HOST_MONO);
  assert.equal(props['--text-sm'], '16px');
  assert.equal(result.fonts.base, 18);
});

/* ─────────────────────────────────────────────── CSS: один тон и токены ───── */

test('tokens.css: акцентные производные считаются от токена хозяина', () => {
  const css = read('web/css/tokens.css');
  for (const name of ['--theme-secondary', '--theme-accent-soft']) {
    const line = css.split('\n').find((row) => row.trim().startsWith(name + ':'));
    assert.ok(line, 'нет ' + name);
    assert.match(line, /var\(--theme-primary\)/, name + ' обязан следовать за акцентом хозяина');
  }
  // Литерал #0053fd остаётся только там, где это самостоятельный цвет:
  // акцент по умолчанию, статус info и первая серия графиков.
  const literals = css.split('\n')
    .filter((row) => /#0053fd/i.test(row) && !row.trim().startsWith('/*'))
    .map((row) => row.trim().split(':')[0]);
  assert.deepEqual(literals, ['--theme-primary', '--ui-blue', '--chart-1'],
    'новые «свои» синие не появляются');
});

test('usage.css: у «Итого» одна плотная заливка и одно скругление', () => {
  const css = read('web/css/usage.css');
  assert.match(css, /--usage-fill:\s*color-mix\(in srgb,[\s\S]*?var\(--card\)\)/,
    'заливка сводится на карточку — плотный тон');
  assert.match(css, /--usage-radius:\s*var\(--radius-lg\)/);
  // Прозрачная заливка на итоговой строке — это та самая ступенька.
  const total = css.slice(css.indexOf('.usage-tbl__row--total > th'), css.indexOf('.usage-tbl__row--total .usage-tbl__params'));
  assert.match(total, /background:\s*var\(--usage-fill\)/);
  assert.ok(!/background:\s*var\(--ui-bg-tertiary\)/.test(total),
    'итоговая строка не должна брать полупрозрачный тон');
  // Никаких заливок, смешанных с transparent: на зелёном они дают второй тон.
  // Проверяем ВСЕ объявления background, а не только те, что начинают строку
  // (правило вердикта пишется одной строкой с селектором), и ловим не только
  // слово `transparent`, но и полупрозрачные токены: --*-soft и --ui-bg-*тысячные
  // раскрываются в color-mix(… transparent), то есть дают ровно ту же ступеньку.
  const opaque = css.replace(/\/\*[\s\S]*?\*\//g, '');
  const translucent = /transparent|--(?:ui-bg-(?:tertiary|quaternary)|(?:ok|warn|danger|info)-soft)\b/;
  let fills = 0;
  for (const block of opaque.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const selector = block[1].replace(/\s+/g, ' ').trim();
    for (const m of block[2].matchAll(/background(?:-color)?\s*:\s*([^;}]+)/g)) {
      const value = m[1].trim();
      fills += 1;
      // Ячейки «Итого» в узкой раскладке обязаны быть прозрачными: заливку
      // несёт строка, иначе один тон ложится дважды.
      if (value === 'transparent' && /--total\s*>\s*(th|td)/.test(selector)) continue;
      assert.ok(!translucent.test(value), 'прозрачная заливка в блоке расхода: ' + value);
    }
  }
  assert.ok(fills >= 5, 'заливок в блоке расхода не нашлось — проверка ослепла');
  // Скругление карточек — общий токен, а не литерал.
  assert.match(css, /\.usage-tbl__row \{[\s\S]*?border-radius:\s*var\(--usage-radius\)/);
  assert.match(css, /\.usage-tbl__wrong \{[\s\S]*?border-radius:\s*var\(--usage-radius\)/);
});

test('w36-*.css: ни своих оттенков, ни радиусов-литералов', () => {
  for (const file of ['w36-spec.css', 'w36-reaction.css', 'w36-team.css']) {
    const css = read('web/css/' + file);
    const hex = css.match(/#[0-9a-fA-F]{3,8}\b/g) || [];
    assert.deepEqual(hex, [], file + ': свои hex-оттенки');
    const rgba = css.match(/\brgba?\(/g) || [];
    assert.deepEqual(rgba, [], file + ': свои rgb()-оттенки');
    const radii = css.match(/border-radius:\s*\d/g) || [];
    assert.deepEqual(radii, [], file + ': радиус литералом');
  }
});

test('скругление блока расхода следует за радиусом хозяина', () => {
  // 12 px у хозяина → --radius-lg 12px, и карточки блока берут его же.
  const palette = buildPalette({ type: 'team-room:theme', scheme: 'light', radius: 12, tokens: {} });
  assert.equal(palette.vars['--radius-lg'], '12px');
  assert.match(read('web/css/usage.css'), /--usage-radius:\s*var\(--radius-lg\)/);
});

/* ─────────────────────────────────────────────── акцент хозяина ──────────── */

test('светлый акцент Hermes (GitHub green) применяется, а текст остаётся читаемым', () => {
  const palette = buildPalette({
    type: 'team-room:theme',
    version: 2,
    scheme: 'light',
    tokens: {
      '--ui-accent': '#2ea043',
      '--ui-base': '#17171a',
      '--ui-bg-chrome': '#ffffff',
      '--ui-bg-editor': '#ffffff'
    }
  });
  // Раньше 3.3:1 отбрасывало акцент целиком — и зелёный блок оставался синим.
  assert.equal(palette.vars['--ui-accent'], '#2ea043');
  assert.equal(palette.vars['--theme-primary'], '#2ea043');
  assert.ok(!palette.rejected.some((item) => item.name === '--ui-accent'));

  // Ссылка и иконки — производная от акцента, но не ниже AA.
  const link = parseColor(palette.vars['--link']);
  assert.ok(link, 'ссылка должна быть цветом');
  assert.ok(contrast(link, parseColor('#ffffff')) >= MIN_CONTRAST, 'ссылка ниже AA');
  assert.equal(palette.vars['--accent-strong'], palette.vars['--link']);

  // Кнопка: белая подпись на затемнённой заливке — как --dt-primary-solid.
  const primary = parseColor(palette.vars['--primary']);
  assert.ok(primary, 'заливка кнопки должна быть цветом');
  assert.ok(contrast(parseColor('#fcfcfc'), primary) >= MIN_CONTRAST, 'белый текст на кнопке ниже AA');
});

test('читаемый акцент не обрастает лишними производными', () => {
  const palette = buildPalette({
    type: 'team-room:theme',
    scheme: 'light',
    tokens: {
      '--ui-accent': '#0053fd',
      '--ui-base': '#17171a',
      '--ui-bg-chrome': '#ffffff',
      '--ui-bg-editor': '#ffffff'
    }
  });
  assert.equal(palette.vars['--ui-accent'], '#0053fd');
  assert.ok(!('--link' in palette.vars), 'синий и так читаем — не переопределяем');
  assert.ok(!('--primary' in palette.vars), 'белый текст на синем читаем — заливку не трогаем');
});

/* ─────────────────────────────────────────────── плагин: что он отдаёт ────── */

test('plugin.js читает шрифты хозяина и помечает сообщение версией 2', () => {
  const plugin = read('desktop-plugin/plugin.js');
  assert.match(plugin, /version:\s*2/, 'сообщение темы — версия 2 (появились шрифты)');
  for (const token of ['--dt-font-sans', '--dt-font-mono', '--dt-base-size']) {
    assert.match(plugin, new RegExp("'" + token + "'"), 'плагин обязан читать ' + token);
  }
  assert.match(plugin, /payload\.fonts\s*=\s*fonts/, 'шрифты уходят странице');
  // Радиус хозяина: сначала --radius (12 px у Hermes), и rem разбирается в px.
  assert.match(plugin, /const RADIUS_TOKENS = \[[^\]]*'--radius',\s*'--radius-lg'\]/,
    'карточный радиус хозяина идёт раньше малого --radius-lg');
  assert.match(plugin, /num \* 16/, 'rem переводится в px');
  // Плагин по-прежнему только читает хозяина: ни setProperty, ни style.* на его DOM.
  assert.ok(!/document\.documentElement\.style\.setProperty/.test(plugin),
    'плагин не пишет в DOM хозяина');
});
