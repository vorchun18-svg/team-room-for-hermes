/**
 * w38-ui.test.mjs — волна 38 (P3): связка экрана задачи, сворачивание,
 * прокрутка, уведомления и запреты вёрстки.
 *
 * Проверяет:
 *   • вопросы — в основном поле вверху (до «Задачи»), в правой колонке их нет
 *     при новом ответе (questions_open);
 *   • «Свернуть всё / Развернуть всё» и сворачивание «Контроля модели»,
 *     «Интерактивного отчёта», «Хронологии» одним компонентом;
 *   • уведомление о новом вопросе — только при разрешении;
 *   • плашка «Работа прервалась: N» и кнопка «Продолжить работу»;
 *   • прокрутка: у края внутренней области колесо уходит окну (Д112),
 *     CSS `overscroll-behavior: auto`;
 *   • ни одного innerHTML в новых модулях и ни одного слова «запрос»
 *     в видимом тексте новых файлов.
 *
 *   node --test tests/w38-ui.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, existsSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { installMiniDom, resetMiniDom, DOC, byClass, textOf, tick } from './mini-dom.mjs';
installMiniDom();

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const read = (rel) => readFileSync(join(ROOT, rel), 'utf8');

const {
  createSection, setAllSections, collapseAllSections, expandAllSections, liveSections,
} = await import('../web/js/views/section-collapse.js');
const { scrollByWheel, installColumnScroll } = await import('../web/js/views/column-scroll.js');
const { buildInterruptedBanner, fetchInterrupted, resumePath } = await import('../web/js/views/w38-interrupted.js');
const { h } = await import('../web/js/util.js');

function memStore() {
  const map = new Map();
  return {
    map,
    has: (k) => map.has(k),
    isOpen: (k, def) => (map.has(k) ? map.get(k) === '1' : def === true),
    set: (k, v) => { map.set(k, v ? '1' : '0'); },
    get: (k) => (map.has(k) ? map.get(k) : null),
  };
}

test('Д111: «Свернуть всё / Развернуть всё» переключают все блоки задачи и помнят выбор', () => {
  resetMiniDom();
  const store = memStore();
  const a = createSection({ key: 'one', requestId: 't_ui', title: 'Первый', store, content: () => DOC.createElement('p') });
  const b = createSection({ key: 'two', requestId: 't_ui', title: 'Второй', store, defaultOpen: true, content: () => DOC.createElement('p') });
  DOC.body.appendChild(a.element);
  DOC.body.appendChild(b.element);
  assert.equal(a.isOpen(), false);
  assert.equal(b.isOpen(), true);

  assert.ok(setAllSections(true, { requestId: 't_ui' }) >= 2);
  assert.equal(a.isOpen(), true);
  assert.equal(b.isOpen(), true);
  assert.equal(store.map.get('one'), '1', 'выбор сохранён за задачей');

  assert.ok(collapseAllSections({ requestId: 't_ui' }) >= 2);
  assert.equal(a.isOpen(), false);
  assert.equal(b.isOpen(), false);
  assert.equal(store.map.get('two'), '0');
  // Печатный expandAll не затирает выбор человека.
  expandAllSections();
  assert.equal(a.isOpen(), true);
  assert.equal(store.map.get('two'), '0', 'печать не перезаписывает выбор');
  a.destroy(); b.destroy();
  assert.equal(liveSections().filter((x) => x.requestId === 't_ui').length, 0);
});

test('Д112: у края внутренней области колесо возвращается окну, в середине — крутит колонку', () => {
  const col = DOC.createElement('div');
  col.clientHeight = 300;
  col.scrollHeight = 900;
  assert.equal(scrollByWheel(col, -120), false, 'верхний край — колесо уходит окну');
  assert.equal(col.scrollTop, 0);
  assert.equal(scrollByWheel(col, 120), true);
  assert.equal(col.scrollTop, 120);
  col.scrollTop = 600;
  assert.equal(scrollByWheel(col, 120), false, 'нижний край — колесо уходит окну');
  assert.equal(col.scrollTop, 600);

  // wheel-обработчик страницы не съедает колесо на краю колонки.
  const root = DOC.createElement('div');
  const main = DOC.createElement('div');
  main.className = 'req__main';
  main.clientHeight = 300; main.scrollHeight = 900; main.scrollTop = 0;
  root.appendChild(main);
  const ctl = installColumnScroll({ root });
  let prevented = false;
  root.dispatch('wheel', { target: main, deltaY: -100, preventDefault() { prevented = true; } });
  assert.equal(prevented, false, 'на верхнем краю окно прокручивается дальше');
  ctl.destroy();
});

test('CSS Д111/Д112: единые сворачиваемые блоки и auto у внутренних областей', () => {
  const css = read('web/css/view-request.css');
  assert.match(css, /overscroll-behavior:\s*auto/);
  assert.ok(!/\.req__main,\s*\n\s*\.req__aside\s*\{[^}]*overscroll-behavior:\s*contain/s.test(css),
    'колонки задачи передают колесо окну на краю');
  const w38 = read('web/css/w38.css');
  assert.match(w38, /\.w38-q__text\s*\{[^}]*font-size:\s*var\(--text-lg\)/);
  assert.match(w38, /\.req-fold\[data-fold="model-guard"\]/);
  assert.match(w38, /\.req-fold\[data-fold="report"\]/);
  assert.match(w38, /\.req-fold\[data-fold="timeline"\]/);
  assert.match(w38, /@media \(max-width: 560px\)/);
  // Токены темы и шрифты не трогали.
  assert.ok(existsSync(join(ROOT, 'web/css/w38.css')));
});

test('экран задачи: вопросы в основном поле до «Задачи», правая колонка их прячет', () => {
  const req = read('web/js/views/request.js');
  const aside = read('web/js/views/request-aside.js');
  const main = req.slice(req.indexOf("const main = h('div', { class: 'req__main'"));
  const iQuestions = main.indexOf("buildQuestionsBlock(detail");
  const iAsk = main.indexOf("const ask = block('ask'");
  assert.ok(iQuestions > 0, 'блок вопросов собирается в основном поле');
  assert.ok(iAsk > iQuestions, 'вопросы стоят выше блока «Задача»');
  assert.match(req, /foldControls\(\)/);
  assert.match(req, /data-action': 'collapse-all'/);
  assert.match(req, /data-action': 'expand-all'/);
  assert.match(req, /setAllSections\(/);
  assert.match(req, /buildInterruptedBanner\(/);
  assert.match(req, /notifyQuestion\(/);
  // Сворачиваемые блоки одним компонентом.
  for (const key of ['model-guard', 'report', 'timeline']) {
    assert.match(req, new RegExp(`foldBlock\\([^)]*\\{\\s*key: '${key}'`), 'блок сворачивается: ' + key);
  }
  assert.match(req, /defaultOpen:\s*g\.problems > 0/, '«Контроль модели» свёрнут без проблем');
  // Правая колонка: при questions_open колонка вопросов не строится.
  assert.match(aside, /const newQuestions = Array\.isArray\(R\.detail && R\.detail\.questions_open\)/);
  assert.match(aside, /if \(!newQuestions\) wrap\.append\(answersCard\(view\)\)/);
  assert.match(aside, /if \(!newQuestions && view\.answeredQs\.length\)/);
});

test('Д110: уведомление о новом вопросе — только при разрешении', async () => {
  const mod = await import('../web/js/shell-features.js');
  assert.equal(typeof mod.notifyQuestion, 'function');
  const made = [];
  const oldStorage = globalThis.localStorage;
  const oldNotification = globalThis.Notification;
  const store = new Map();
  globalThis.localStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
  class FakeNotification {
    constructor(title, opts) { made.push({ title, opts }); }
  }
  FakeNotification.permission = 'granted';
  globalThis.Notification = FakeNotification;
  try {
    store.set('teamroom:notify', 'false');
    assert.equal(mod.notifyQuestion('Новый вопрос', 'Текст'), false, 'выключено — молчим');
    assert.equal(made.length, 0);
    store.set('teamroom:notify', 'true');
    assert.equal(mod.notifyQuestion('Новый вопрос', 'Как принимать оплату?'), true);
    assert.equal(made.length, 1);
    assert.equal(made[0].title, 'Новый вопрос');
    assert.match(made[0].opts.body, /Как принимать оплату/);
    FakeNotification.permission = 'denied';
    assert.equal(mod.notifyQuestion('Ещё', 'Текст'), false, 'разрешения нет — молчим');
    assert.equal(made.length, 1);
  } finally {
    globalThis.localStorage = oldStorage;
    globalThis.Notification = oldNotification;
  }
});

test('Д113: плашка «Работа прервалась: N» и кнопка «Продолжить работу»', async () => {
  resetMiniDom();
  const posted = [];
  const api = { async post(path, body) { posted.push({ path, body }); return { ok: true, resumed: 1 }; } };
  const banner = buildInterruptedBanner({
    payload: {
      count: 1,
      items: [{ root_id: 't_b38a0001', title: 'Проект', cards: [
        { id: 't_b38a0004', assignee: 'team-cfo', status: 'running', reason: 'воркер не отвечает', pid_dead: true },
      ], since: 1796000000 }],
    },
    requestId: 't_b38a0001', api, toast: () => {}, refresh: async () => {},
  });
  assert.ok(banner);
  assert.match(textOf(banner), /Работа прервалась: 1/);
  assert.match(textOf(banner), /t_b38a0004/);
  const btn = banner.querySelector('[data-action="resume-work"]');
  assert.ok(btn);
  assert.match(textOf(btn), /Продолжить работу/);
  btn.dispatch('click', { preventDefault() {}, stopPropagation() {} });
  await tick();
  assert.deepEqual(posted[0], { path: '/api/requests/t_b38a0001/resume', body: {} });
  // Для чужой задачи баннера нет.
  assert.equal(buildInterruptedBanner({ payload: { count: 1, items: [{ root_id: 't_other', cards: [] }] }, requestId: 't_mine' }), null);
  assert.equal(resumePath('t_1'), '/api/requests/t_1/resume');

  const got = await fetchInterrupted({ async get() { return { count: 2, items: [] }; } }, 'cafe');
  assert.equal(got.count, 2);
  const empty = await fetchInterrupted({ async get() { throw new Error('404'); } }, 'cafe');
  assert.deepEqual(empty, { count: 0, items: [] });
});

test('запреты: никакого innerHTML в новых модулях; видимый текст без слова «запрос»', () => {
  for (const rel of ['web/js/views/w38-model.js', 'web/js/views/w38-questions.js',
    'web/js/views/w38-interrupted.js', 'web/js/views/project.js']) {
    const src = read(rel);
    assert.equal(/innerHTML\s*=/.test(src), false, rel + ': innerHTML запрещён');
    assert.equal(/insertAdjacentHTML/.test(src), false, rel + ': insertAdjacentHTML запрещён');
    assert.equal(/https?:\/\//.test(src), false, rel + ': внешних CDN нет');
  }
  for (const rel of ['web/js/views/w38-questions.js', 'web/js/views/w38-interrupted.js', 'web/js/views/project.js']) {
    const src = read(rel);
    // Строковые литералы видимого текста не должны содержать «запрос» (и падежи).
    const strings = src.match(/'[^'\n]{8,}'/g) || [];
    for (const s of strings) {
      assert.ok(!/запрос/i.test(s), rel + ': слово «запрос» в видимом тексте: ' + s);
    }
  }
});
