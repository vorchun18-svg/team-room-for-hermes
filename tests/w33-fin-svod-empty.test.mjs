/**
 * w33-fin-svod-empty.test.mjs — P2-7: у задачи БЕЗ свода есть выход.
 *
 * Раньше ветка `synthesis.state === 'none'` рисовала только «Ответа нет ·
 * Повторить». Теперь там же плашка «Собрать картину» (действие `picture_request`)
 * и поле «Ваши замечания» — кроме архива.
 *
 * Запуск: node --test tests/w33-fin-svod-empty.test.mjs
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { installMiniDom, resetMiniDom, DOC, byClass, byData, textOf } from './mini-dom.mjs';

installMiniDom();

const { createAnswer } = await import('../web/js/views/request-answer.js');

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

function makeDetail(over = {}) {
  return Object.assign({
    id: 't_root_empty',
    room: 'cafe',
    status: 'done',
    open_questions: [],
    next_steps: [],
    decisions: [],
    tree: [],
    answers: { summary: {} },
    synthesis: { state: 'none' },
  }, over);
}

function makeStand(detail, posted) {
  resetMiniDom();
  const R = {
    ctx: {
      api: {
        async post(path, body) {
          posted.push({ path, body });
          return { ok: true };
        },
      },
      toast() {},
      room: { id: 'cafe' },
      navigate() {},
    },
    rid: detail.id,
    roomId: String(detail.room || 'cafe'),
    state: { version: null },
    get detail() { return detail; },
    async refresh() {},
    render() {},
    cloneRequest() {},
  };
  const { buildAnswer } = createAnswer(R);
  const host = DOC.createElement('div');
  DOC.body.appendChild(host);
  host.appendChild(buildAnswer());
  return host;
}

test('без свода: плашка «Собрать картину» и метка «к этому пункту»', () => {
  const host = makeStand(makeDetail(), []);
  const plaque = byClass(host, 'svod-pic-empty')[0];
  assert.ok(plaque, 'плашка «Собрать картину» нарисована');
  const btn = byData(plaque, 'data-action', 'picture-request')[0];
  assert.ok(btn, 'кнопка «Собрать картину»');
  assert.match(textOf(btn), /Собрать картину/);
  // Волна 36: своего поля у свода больше нет — только метка в единственное поле.
  assert.equal(byClass(host, 'svod-disc__text').length, 0, 'поля «Ваши замечания» нет');
  const point = byData(host, 'data-action', 'point-anchor')[0];
  assert.ok(point, 'кнопка «к этому пункту» нарисована');
  assert.match(textOf(host), /Сообщение по задаче/);
  const empty = byClass(host, 'req-empty')[0];
  assert.ok(empty, 'прежний текст «Ответа нет» остался');
});

test('«Собрать картину» у пустого свода шлёт picture_request', async () => {
  const posted = [];
  const host = makeStand(makeDetail(), posted);
  const btn = byData(host, 'data-action', 'picture-request')[0];
  btn.dispatch('click');
  await tick();
  assert.equal(posted.length, 1);
  assert.equal(posted[0].path, '/api/requests/t_root_empty/actions');
  assert.deepEqual(posted[0].body, { action: 'picture_request' });
});

test('архив: ни плашки, ни поля (только прежний вид)', () => {
  const host = makeStand(makeDetail({ archived: true }), []);
  assert.equal(byClass(host, 'svod-pic-empty').length, 0);
  assert.equal(byClass(host, 'svod-disc__text').length, 0);
  assert.ok(byClass(host, 'req-empty')[0], 'прежний текст «Ответа нет» остался');
});
