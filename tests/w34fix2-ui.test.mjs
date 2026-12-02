/**
 * w34fix2-ui.test.mjs — доводчик F3 волны 34 (клиент).
 *
 * Что проверяем:
 *  * сырые метки «[Михаил · …]» в ленте заменяются подписью владельца ПРИ
 *    ОТОБРАЖЕНИИ (данные комментариев не меняются — по ним разбирает сервер);
 *  * у плашки «Ждёт вашего ответа» есть рабочая ссылка «Перейти к вопросу»;
 *  * «Пакет решений» больше не вход: неблокирующие вопросы в общем списке;
 *  * плашка расхода считает карточки, «перезапуск» назван по смыслу;
 *  * в видимом тексте web/js нет слова «Михаил» и «пакет»-входов Д81.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join, relative } from 'node:path';

import { installMiniDom, resetMiniDom, DOC } from './mini-dom.mjs';

installMiniDom();

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..');

const owner = await import('../web/js/participant-label.js');
const thread = await import('../web/js/views/request-thread.js');
const badge = await import('../web/js/views/activity-badge.js');
const usage = await import('../web/js/views/usage-table.js');

/* ─────────────────────────── метки владельца в ленте ────────────────────── */

test('метки «[Михаил · …]» заменяются при отображении, данные не трогаются', () => {
  owner.resetOwnerName();
  const raw = '[Михаил · решение d_1 «Согласовать»] Принять: да';
  assert.equal(owner.displayOwnerMarks(raw), '[Вы · решение d_1 «Согласовать»] Принять: да');

  owner.setOwnerName('Анна');
  assert.equal(owner.displayOwnerMarks(raw), '[Анна · решение d_1 «Согласовать»] Принять: да');
  assert.equal(owner.displayOwnerMarks('[Михаил] напоминание'), '[Анна] напоминание');
  assert.equal(owner.displayOwnerMarks('Михаил написал в тексте'), 'Михаил написал в тексте',
    'обычная проза человека не переписывается');
  assert.equal(owner.displayOwnerMarks(raw), '[Анна · решение d_1 «Согласовать»] Принять: да');
  assert.equal(raw, '[Михаил · решение d_1 «Согласовать»] Принять: да', 'входная строка не изменена');
  owner.resetOwnerName();
});

function makeCtx() {
  return {
    room: { id: 'cafe', title: 'Кофейня', members: [] },
    toast: () => {},
    api: {
      post: async () => ({ message: null, thread: null }),
      get: async () => ({}),
    },
  };
}

test('DOM: в ленте видно имя владельца, а не метку «Михаил»', () => {
  resetMiniDom();
  owner.resetOwnerName();
  owner.setOwnerName('Анна');
  const detail = {
    id: 't_root1', status: 'done',
    thread: [{
      id: 'c1', at: 1793160000, author_kind: 'mikhail', author: 'mikhail',
      author_label: 'Анна', kind: 'message',
      text: '[Михаил · закрыто как неактуальное «старый вопрос»] причина: ответ дан',
    }],
  };
  const host = DOC.createElement('div');
  DOC.body.appendChild(host);
  const ctl = thread.mountThread(host, makeCtx(), { roomId: 'cafe', rid: 't_root1', detail });
  ctl.expand();
  const body = host.querySelector('.thr-msg__text').textContent;
  assert.match(body, /\[Анна · закрыто как неактуальное/);
  assert.doesNotMatch(body, /\[Михаил/);
  assert.match(detail.thread[0].text, /\[Михаил · закрыто/, 'данные комментария не переписаны');
  ctl.destroy();
  owner.resetOwnerName();
});

/* ───────────────────── плашка «Ждёт вашего ответа»: кнопка ──────────────── */

test('плашка «Ждёт вашего ответа» ведёт к вопросам рабочей ссылкой', () => {
  resetMiniDom();
  const el = badge.activityBadge({
    state: 'waiting_human', label: 'Работа ждёт вашего ответа: вопросов — 2',
    steps_total: 3, steps_done: 1, since: 1000, cards: [],
  });
  assert.ok(el, 'плашка есть');
  const link = el.querySelector('.req-act__go');
  assert.ok(link, 'у «ждёт вашего ответа» есть переход, а не только текст');
  assert.equal(link.getAttribute('href'), '#questions');
  assert.match(link.textContent, /Перейти к вопросу/);

  const host = DOC.createElement('div');
  host.setAttribute('data-questions', '');
  host.setAttribute('id', 'questions');
  DOC.body.appendChild(host);
  assert.equal(badge.gotoQuestions(DOC), true, 'блок вопросов найден');
  assert.ok(host.classList.contains('is-flash'), 'блок подсвечен — человек видит, куда пришёл');
});

test('плашка «работает» кнопки к вопросам не показывает (нечего отвечать)', () => {
  resetMiniDom();
  const el = badge.activityBadge({
    state: 'working', label: 'Руководитель работает', steps_total: 3, steps_done: 1,
    since: 1000, cards: [],
  });
  assert.equal(el.querySelector('.req-act__go'), null);
});

/* ───────────────────────── таблица расхода: карточки ────────────────────── */

test('расход: «перезапуск» назван по смыслу, а не «не на той модели»', () => {
  const wrong = usage.wrongModelModel({
    count: 1, tokens: 45761491, cost_usd: 0.19, wrong: 0, restart_cards: 1,
    restarts_tokens: 15761491,
    items: [
      { card_id: 'k1', title: 'Кофейня', verdict: 'restart_waste', tokens: 5000000, calls: 2 },
      { card_id: 'k1', title: 'Кофейня', verdict: 'restart_waste', tokens: 6000000, calls: 2 },
      { card_id: 'k1', title: 'Кофейня', verdict: 'restart_waste', tokens: 4761491, calls: 2 },
    ],
  });
  assert.equal(wrong.count, 1, 'одна карточка');
  assert.equal(wrong.wrongCount, 0, 'чужой модели нет');
  assert.equal(wrong.restartCount, 1, 'перезапуск — отдельно');
});

/* ────────────────────────────── сканер текста ───────────────────────────── */

function jsFiles(dir, out = []) {
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    const st = statSync(full);
    if (st.isDirectory()) jsFiles(full, out);
    else if (name.endsWith('.js')) out.push(full);
  }
  return out;
}

function stringLiterals(src) {
  const out = [];
  const clean = String(src).replace(/\/\*[\s\S]*?\*\//g, '');
  for (const rawLine of clean.split(/\r?\n/)) {
    const line = rawLine.replace(/(^|[\s({[,;:=!?&|])\/\/.*$/, '$1');
    const re = /(['"`])((?:\\.|(?!\1)[^\\])*?)\1/g;
    let m;
    while ((m = re.exec(line)) !== null) out.push(m[2]);
  }
  return out;
}

test('видимый текст web/js: нет «Михаил» и входов «пакет»', () => {
  const bad = [];
  const banned = /Михаил|Пакет решений|Пакет ещё не собран|Собрать пакет|Передать в комнату/;
  for (const file of jsFiles(join(ROOT, 'web', 'js'))) {
    for (const text of stringLiterals(readFileSync(file, 'utf8'))) {
      if (banned.test(text)) bad.push(relative(ROOT, file) + ': ' + text.slice(0, 70));
    }
  }
  assert.deepEqual(bad, [], 'имя владельца — из настройки; «пакет» убран без замены');
});
