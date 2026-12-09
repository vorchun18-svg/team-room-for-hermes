/**
 * w36-reaction.js — K1 волны 36 (Д91): видимая реакция руководителя на сообщение
 * человека.
 *
 * Что показывает
 * --------------
 * Под каждым сообщением человека в ленте — цепочка
 * «получено → читает → учтено в версии N» и, если руководитель её оставил,
 * краткий итог (`reaction.summary`), сохранённые файлы/навыки (`artifacts`) и
 * вопросы к человеку (`questions`). У вопроса необязательное поле `kind`:
 * `"ask"` — вопрос/решение человека (идёт в «Вопрос к вам» и в правую колонку),
 * `"note"` — просто сообщение руководителя (остаётся под сообщением строкой
 * «Руководитель также сообщил»). Нет `kind` (старый сервер) — считаем `"ask"`.
 * Те же вопросы-«ask» попадают в правую колонку — блок «Нужно ваше решение»
 * (`reactionQuestionsCard`); заметки туда НЕ попадают.
 *
 * Чего НЕ делает
 * --------------
 * * ничего не выдумывает: состояние берётся только из поля `reaction` контракта
 *   K1; нет реакции или `state:"none"` — слот остаётся пустым, и работает
 *   обычный статус доставки волны 34;
 * * ничего не пишет на сервер и не вызывает моделей — только разбор уже
 *   полученных данных;
 * * не создаёт новых действий: вопросы — чтение, ответить можно существующим
 *   «Сообщением по задаче» внизу страницы.
 *
 * «Видено» (бейдж на вкладке задачи)
 * ----------------------------------
 * Сервер отдаёт только `last_reaction_at`; сколько ответов человек уже видел,
 * сервер знать не может. Отметка живёт в localStorage по паре «комната + задача»
 * и времени реакции (`teamroom.w36.reactions.<комната>`): `last` — последняя
 * известная реакция, `seen` — до какого времени человек её видел. Бейдж-точка на
 * вкладке задачи горит, пока `last > seen`. Когда цепочка реакции отрисована в
 * ленте, отметка обновляется — событие `w36:reaction-seen` перерисовывает вкладки.
 *
 * Модуль без побочных эффектов при импорте: DOM трогают только билдеры, поэтому
 * проверяется node --test на фикстурах cafe/laundry/freight.
 */

import { h, timeAgo } from '../util.js';
import { icon } from '../icons.js';
import { ensureCss } from '../ui.js';

/** Стили K1 — отдельным файлом (ensureCss дедуплицирует по href). */
export const W36_REACTION_CSS = 'css/w36-reaction.css';

/** Событие «человек увидел цепочку реакции» — по нему вкладки снимают точку. */
export const REACTION_SEEN_EVENT = 'w36:reaction-seen';
/** Событие «появилось новое время реакции» — вкладки ставят точку. */
export const REACTION_CHANGED_EVENT = 'w36:reaction-changed';

/** Состояния контракта K1, которые рисуются. `none`/мусор — не рисуются. */
export const REACTION_STATES = ['received', 'reading', 'accounted', 'needs_you'];

/** Виды пунктов `reaction.questions` (K1): вопрос человеку или заметка. */
export const QUESTION_KINDS = ['ask', 'note'];

/**
 * Обрезать машинный хвост вопроса (старый сервер): текст с тройными кавычками
 * (```, """, ''') или с фигурной скобкой JSON (`{ "…`) обрезается ДО этого
 * места. Так внутренний JSON задания не попадает в «Вопрос к вам» и в правую
 * колонку. Обычный текст без машинных меток не меняется.
 * @param {string} value
 * @returns {string}
 */
export function cleanQuestionText(value) {
  let out = text(value);
  if (!out) return '';
  const cuts = [];
  const fence = out.search(/```|"""|'''/);
  if (fence >= 0) cuts.push(fence);
  const brace = out.search(/\{\s*"/);
  if (brace >= 0) cuts.push(brace);
  if (!cuts.length) return out;
  out = out.slice(0, Math.min(...cuts)).trim();
  // После обрезки мог остаться «хвост-анонс» («…задание:», «…текст —»):
  // убираем висящие двоеточия, тире и запятые. Слова не трогаем.
  out = out.replace(/[\s:;,\-–—]+$/u, '').trim();
  return out;
}


/**
 * Шаги цепочки для состояния. «Учтено в версии N» — третий шаг, версия только
 * из ответа руководителя.
 * @param {string} state
 * @param {number} version
 * @returns {{key:string,label:string,mark:'done'|'current'|'todo'}[]}
 */
export function reactionSteps(state, version) {
  const accounted = version ? 'учтено в версии ' + version : 'учтено';
  if (state === 'received') {
    return [
      { key: 'received', label: 'получено', mark: 'current' },
      { key: 'reading', label: 'читает', mark: 'todo' },
      { key: 'accounted', label: 'учтено', mark: 'todo' },
    ];
  }
  if (state === 'reading') {
    return [
      { key: 'received', label: 'получено', mark: 'done' },
      { key: 'reading', label: 'читает', mark: 'current' },
      { key: 'accounted', label: 'учтено', mark: 'todo' },
    ];
  }
  if (state === 'needs_you') {
    return [
      { key: 'received', label: 'получено', mark: 'done' },
      { key: 'reading', label: 'читает', mark: 'done' },
      { key: 'needs_you', label: 'нужен ваш ответ', mark: 'current' },
    ];
  }
  return [
    { key: 'received', label: 'получено', mark: 'done' },
    { key: 'reading', label: 'читает', mark: 'done' },
    { key: 'accounted', label: accounted, mark: 'current' },
  ];
}

function text(value) {
  return String(value === null || value === undefined ? '' : value).trim();
}

/**
 * Привести `item.reaction` к виду для отрисовки.
 * @param {object|null} reaction поле контракта K1
 * @returns {{state:string,version:number,cardId:string,at:number,summary:string,
 *   questions:{text:string}[],artifacts:{path:string,label:string}[],steps:Array}|null}
 */
export function reactionModel(reaction) {
  const r = reaction && typeof reaction === 'object' ? reaction : null;
  if (!r) return null;
  const state = text(r.state);
  if (!REACTION_STATES.includes(state)) return null;
  const version = Math.max(0, Number(r.version) || 0);
  const questions = (Array.isArray(r.questions) ? r.questions : [])
    .map((q) => {
      const box = q && typeof q === 'object' ? q : { text: q };
      const raw = text(box.text);
      // K1+: kind «ask» — вопрос/решение человека, «note» — просто сообщение
      // руководителя. Нет kind (старый сервер) или незнакомое значение — ask:
      // вопрос, присланный старым сервером, не должен исчезнуть.
      const kind = text(box.kind).toLowerCase() === 'note' ? 'note' : 'ask';
      // Машинный хвост JSON режем только у вопроса: заметка — обычный текст.
      const body = kind === 'note' ? raw : cleanQuestionText(raw);
      return { text: body, kind };
    })
    .filter((q) => q.text);
  const asks = questions.filter((q) => q.kind === 'ask');
  const notes = questions.filter((q) => q.kind === 'note');
  const artifacts = (Array.isArray(r.artifacts) ? r.artifacts : [])
    .map((a) => {
      const box = a && typeof a === 'object' ? a : { path: a };
      const path = text(box.path);
      const label = text(box.label) || path;
      return path || label ? { path, label } : null;
    })
    .filter(Boolean);
  return {
    state,
    version,
    cardId: text(r.card_id),
    at: Number(r.at) || 0,
    summary: text(r.summary),
    questions,
    asks,
    notes,
    artifacts,
    steps: reactionSteps(state, version),
  };
}

/* ───────────────────────────────────────────── «видено» (localStorage) ───── */

/** Префикс ключа отметок K1: свой, чтобы не путать с реакциями вопросов волны 20. */
export const REACTION_SEEN_KEY = 'teamroom.w36.reactions.';

const MEMORY = new Map();
const CACHE = new Map();

function storageOf() {
  try {
    if (typeof localStorage !== 'undefined' && localStorage
      && typeof localStorage.getItem === 'function') return localStorage;
  } catch { /* приватный режим/тесты */ }
  return null;
}

function keyOf(roomId) {
  const id = text(roomId) || 'unknown';
  return REACTION_SEEN_KEY + id;
}

function readState(roomId) {
  const key = keyOf(roomId);
  if (CACHE.has(key)) return CACHE.get(key);
  let state = { seen: {}, last: {} };
  try {
    const store = storageOf();
    const raw = store ? store.getItem(key) : (MEMORY.has(key) ? MEMORY.get(key) : null);
    const parsed = raw ? JSON.parse(String(raw)) : null;
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      const seen = parsed.seen && typeof parsed.seen === 'object' ? parsed.seen : {};
      const last = parsed.last && typeof parsed.last === 'object' ? parsed.last : {};
      const clean = (src) => {
        const out = {};
        for (const [rid, at] of Object.entries(src)) {
          const num = Number(at) || 0;
          if (rid && num) out[String(rid)] = num;
        }
        return out;
      };
      state = { seen: clean(seen), last: clean(last) };
    }
  } catch { /* битое хранилище — начинаем с чистого */ }
  CACHE.set(key, state);
  return state;
}

function saveState(roomId, state) {
  const key = keyOf(roomId);
  CACHE.set(key, state);
  const raw = JSON.stringify({ v: 1, seen: state.seen, last: state.last });
  try {
    const store = storageOf();
    if (store && typeof store.setItem === 'function') store.setItem(key, raw);
    else MEMORY.set(key, raw);
  } catch { /* переполнено — живём в памяти процесса */ }
}

function emitReaction(name, roomId, rid, at) {
  const doc = globalThis.document;
  if (!doc || typeof doc.dispatchEvent !== 'function') return;
  try {
    const Ctor = globalThis.CustomEvent;
    if (typeof Ctor === 'function') doc.dispatchEvent(new Ctor(name, { detail: { roomId, rid, at } }));
  } catch { /* старый браузер — вкладки обновятся следующим переходом */ }
}

/**
 * Запомнить последнюю известную реакцию задачи (из `detail.last_reaction_at`).
 * Вызывается при каждом чтении страницы задачи; новая реакция делает задачу
 * «непрочитанной», пока цепочка не отрисована.
 * @returns {boolean} стало ли известно более новое время
 */
export function noteReactionDetail(roomId, rid, detail) {
  const room = text(roomId);
  const id = text(rid);
  const at = Number(detail && detail.last_reaction_at) || 0;
  if (!room || !id || !at) return false;
  const state = readState(room);
  if (at <= (state.last[id] || 0)) return false;
  state.last[id] = at;
  saveState(room, state);
  emitReaction(REACTION_CHANGED_EVENT, room, id, at);
  return true;
}

/** Есть ли на задаче ответ руководителя, который человек ещё не видел. */
export function reactionUnread(roomId, rid) {
  const room = text(roomId);
  const id = text(rid);
  if (!room || !id) return false;
  const state = readState(room);
  return (state.last[id] || 0) > (state.seen[id] || 0);
}

/** «Человек открыл ответ»: отметить всё до времени `at` прочитанным. */
export function markReactionSeen(roomId, rid, at) {
  const room = text(roomId);
  const id = text(rid);
  const ts = Number(at) || 0;
  if (!room || !id || !ts) return false;
  const state = readState(room);
  if (ts <= (state.seen[id] || 0)) return false;
  state.seen[id] = ts;
  saveState(room, state);
  emitReaction(REACTION_SEEN_EVENT, room, id, ts);
  return true;
}

/**
 * Отметить ответ увиденным, ТОЛЬКО если диалог раскрыт: свёрнутый блок держит
 * ленту в DOM, но человек её не видит — точка на вкладке должна остаться.
 * @param {string} roomId
 * @param {string} rid
 * @param {object} detail
 * @param {boolean} open раскрыт ли «Диалог по задаче»
 * @returns {boolean}
 */
export function markReactionSeenIfOpen(roomId, rid, detail, open) {
  if (!open) return false;
  const at = Number(detail && detail.last_reaction_at) || 0;
  return at ? markReactionSeen(roomId, rid, at) : false;
}

/** Сколько ответов на задаче человек ещё не видел (по ленте и отметке). */
export function unreadReactionCount(detail, roomId, rid) {
  const state = readState(roomId);
  const seen = Number(state.seen[text(rid)]) || 0;
  const list = detail && Array.isArray(detail.thread) ? detail.thread : [];
  let count = 0;
  for (const item of list) {
    const model = reactionModel(item && item.reaction);
    if (model && model.at && model.at > seen) count += 1;
  }
  return count;
}

/** Сброс памяти модуля (тесты; localStorage чистит сам тест). */
export function resetReactionStore() {
  MEMORY.clear();
  CACHE.clear();
}

/* ───────────────────────────────────────────────────── под сообщением ───── */

function chainNode(model) {
  const label = 'Что стало с сообщением: ' + model.steps.map((s) => s.label).join(' → ');
  const nodes = [];
  model.steps.forEach((step, i) => {
    if (i) nodes.push(h('span', { class: 'w36-reaction__arrow', 'aria-hidden': 'true' }, '→'));
    nodes.push(h('span', {
      class: 'w36-reaction__step w36-reaction__step--' + step.mark,
      'data-step': step.key,
    }, step.mark === 'done' ? icon('check', { size: 10 }) : null, h('span', null, step.label)));
  });
  return h('div', { class: 'w36-reaction__chain', role: 'status', 'aria-label': label }, nodes);
}

/** Прокрутить к блоку «Нужно ваше решение» в правой колонке и подсветить его. */
export function revealDecisions() {
  const doc = globalThis.document;
  if (!doc || typeof doc.querySelector !== 'function') return false;
  let host = null;
  try { host = doc.querySelector('[data-w36-decisions]'); } catch { host = null; }
  if (!host) return false;
  try { host.scrollIntoView({ behavior: 'smooth', block: 'center' }); } catch { /* без плавности */ }
  try {
    host.classList.add('is-flash');
    setTimeout(() => { try { host.classList.remove('is-flash'); } catch { /* узел другой */ } }, 1400);
  } catch { /* нет классов */ }
  return true;
}

/**
 * Вид реакции под сообщением. Нет реакции/`none` — `null` (ничего не выдумываем).
 * @param {object|null} reaction `item.reaction`
 * @returns {HTMLElement|null}
 */
export function reactionBlock(reaction) {
  const model = reactionModel(reaction);
  if (!model) return null;
  ensureCss(W36_REACTION_CSS);
  const box = h('div', {
    class: 'w36-reaction',
    'data-w36-state': model.state,
    'data-w36-reaction-at': model.at ? String(model.at) : null,
  });
  box.appendChild(chainNode(model));
  // P2-1: состояние received значит «ответа ещё нет». Не пишем ложное
  // «ответ N дн назад» — вместо него честная строка. У остальных состояний
  // время ответа остаётся прежним.
  if (model.state === 'received') {
    box.appendChild(h('div', { class: 'w36-reaction__meta small muted' },
      h('span', { class: 'w36-reaction__at', title: 'Руководитель ещё не ответил' },
        'Получено, ответа пока нет')));
  } else if (model.at) {
    box.appendChild(h('div', { class: 'w36-reaction__meta small muted' },
      h('span', { class: 'w36-reaction__at', title: 'Время ответа руководителя' },
        'ответ ' + timeAgo(model.at))));
  }
  // «Итог руководителя» — только когда итог действительно есть и состояние
  // говорит, что ответ был. У received итога быть не может: старый сервер
  // иногда присылал сюда чужой итог карточки — не показываем его как ответ.
  if (model.summary && model.state !== 'received') {
    box.appendChild(h('div', { class: 'w36-reaction__summary' },
      h('div', { class: 'w36-reaction__cap' }, 'Итог руководителя'),
      h('div', { class: 'w36-reaction__summary-text' }, model.summary)));
  }
  if (model.artifacts.length) {
    box.appendChild(h('div', { class: 'w36-reaction__artifacts' },
      h('span', { class: 'w36-reaction__cap' }, 'Сохранено'),
      h('span', { class: 'w36-reaction__chips' }, model.artifacts.map((a) => h('span', {
        class: 'w36-reaction__artifact', title: 'Сохранено руководителем: ' + a.label,
      }, icon('file-text', { size: 11 }), h('span', null, a.label))))));
  }
  // K1+: заметки руководителя — под сообщением, спокойным цветом. Это НЕ
  // вопрос: в правую колонку «Нужно ваше решение» они не попадают.
  if (model.notes.length) {
    box.appendChild(h('div', {
      class: 'w36-reaction__notes', 'data-w36-notes': String(model.notes.length),
    },
    h('div', { class: 'w36-reaction__cap' }, 'Руководитель также сообщил'),
    h('ul', { class: 'w36-reaction__notelist' },
      model.notes.map((q) => h('li', { class: 'w36-reaction__note' }, q.text)))));
  }
  if (model.asks.length) {
    const list = h('ul', { class: 'w36-reaction__qlist' },
      model.asks.map((q) => h('li', { class: 'w36-reaction__q' }, q.text)));
    box.appendChild(h('div', { class: 'w36-reaction__questions' },
      h('div', { class: 'w36-reaction__qhead' },
        h('span', { class: 'w36-reaction__cap' }, 'Вопрос к вам'),
        h('button', {
          type: 'button', class: 'btn btn--link btn--sm w36-reaction__qgo',
          title: 'Перейти к блоку «Нужно ваше решение» в правой колонке',
          onclick: (ev) => { if (ev && ev.preventDefault) ev.preventDefault(); revealDecisions(); },
        }, 'в «Нужно ваше решение» →')),
      list));
  }
  return box;
}

/**
 * Заполнить пустой слот P1 под сообщением (`.thr-msg__reaction-slot`).
 * Слот только рисует; «прочитано» отмечает лента, когда «Диалог по задаче»
 * раскрыт (`markReactionSeenIfOpen`), — свёрнутый блок точку не снимает.
 *
 * @param {HTMLElement|null} slot узел `data-w36-reaction`
 * @param {object} item элемент ленты
 * @param {{roomId?:string, rid?:string}} [opts] зарезервировано под контекст ленты
 * @returns {HTMLElement|null} что вставили
 */
export function fillReactionSlot(slot, item, opts = {}) {
  if (!slot) return null;
  const model = reactionModel(item && item.reaction);
  if (!model) {
    if (typeof slot.replaceChildren === 'function') slot.replaceChildren();
    else slot.textContent = '';
    return null;
  }
  const node = reactionBlock(item.reaction);
  if (!node) return null;
  if (typeof slot.replaceChildren === 'function') slot.replaceChildren(node);
  else { slot.textContent = ''; slot.appendChild(node); }
  return node;
}

/* ───────────────────────────────────── правая колонка «Нужно ваше решение» ─ */

/**
 * Вопросы руководителя из реакций ленты — по порядку сообщений.
 * @param {object} detail ответ `GET /api/requests/<rid>`
 * @returns {{id:string,messageId:string,at:number,text:string}[]}
 */
export function reactionQuestions(detail) {
  const list = detail && Array.isArray(detail.thread) ? detail.thread : [];
  const out = [];
  const seen = new Set();
  for (const item of list) {
    // K1 — реакция на сообщение ЧЕЛОВЕКА; чужие `reaction` (если появятся) не наши.
    if (!item || (item.author_kind !== 'mikhail' && item.author !== 'mikhail')) continue;
    const model = reactionModel(item.reaction);
    // В «Нужно ваше решение» идут ТОЛЬКО вопросы (kind: "ask"). Заметки
    // руководителя (kind: "note") остаются под сообщением и решением не являются.
    if (!model || !model.asks.length) continue;
    for (const q of model.asks) {
      const key = q.text.toLowerCase().replace(/\s+/g, ' ').trim();
      if (!key || seen.has(key)) continue;
      seen.add(key);
      out.push({
        id: String(item.id || ''),
        messageId: String(item.id || ''),
        at: model.at || Number(item.at) || 0,
        text: q.text,
      });
    }
  }
  // Новые — первыми: в «Нужно ваше решение» человек ищет то, что спросили сейчас,
  // а не прокручивает историю. Дубли одного вопроса (сервер привязывает один ответ
  // к нескольким сообщениям) не повторяем.
  out.sort((a, b) => b.at - a.at);
  return out;
}

/** Показать сообщение в ленте: раскрыть «Диалог по задаче», если он свёрнут. */
export function revealMessage(messageId) {
  const doc = globalThis.document;
  const id = String(messageId || '');
  if (!doc || !id || typeof doc.querySelector !== 'function') return false;
  const safe = id.replace(/["\\]/g, '\\$&');
  const find = () => {
    try { return doc.querySelector('[data-id="' + safe + '"]'); } catch { return null; }
  };
  let host = find();
  if (!host) {
    let sec = null;
    try { sec = doc.querySelector('[data-thread]'); } catch { sec = null; }
    const toggle = sec && sec.querySelector ? sec.querySelector('.sec__toggle') : null;
    if (toggle && typeof toggle.click === 'function') toggle.click();
    host = find();
    if (!host && typeof setTimeout === 'function') setTimeout(() => {
      const late = find();
      if (late && typeof late.scrollIntoView === 'function') {
        try { late.scrollIntoView({ behavior: 'smooth', block: 'center' }); } catch { /* без плавности */ }
      }
    }, 0);
  }
  if (!host || typeof host.scrollIntoView !== 'function') return false;
  try { host.scrollIntoView({ behavior: 'smooth', block: 'center' }); } catch { /* без плавности */ }
  try {
    host.classList.add('is-flash');
    setTimeout(() => { try { host.classList.remove('is-flash'); } catch { /* узел другой */ } }, 1400);
  } catch { /* нет классов */ }
  return true;
}

/**
 * Блок «Нужно ваше решение» для правой колонки: вопросы руководителя из его
 * ответов на сообщения человека. Только чтение — без полей и без новых действий;
 * ответить можно существующим «Сообщением по задаче» внизу страницы.
 *
 * @param {object} detail
 * @returns {HTMLElement|null}
 */
export function reactionQuestionsCard(detail) {
  const questions = reactionQuestions(detail);
  if (!questions.length) return null;
  ensureCss(W36_REACTION_CSS);
  // Колонка — для решения, а не для чтения всей истории: показываем 12 самых
  // свежих уникальных вопросов, остальные остаются под сообщениями в диалоге.
  const shown = questions.slice(0, 12);
  const rest = questions.length - shown.length;
  const list = h('ol', { class: 'w36-decisions__list' }, shown.map((q, i) => h('li', {
    class: 'w36-decisions__row', 'data-w36-question': String(i + 1),
  },
  h('div', { class: 'w36-decisions__text' }, q.text),
  h('div', { class: 'w36-decisions__src small muted' },
    q.at ? h('span', null, 'из ответа ' + timeAgo(q.at)) : h('span', null, 'из ответа руководителя'),
    q.messageId ? h('button', {
      type: 'button', class: 'btn btn--link btn--sm w36-decisions__go',
      title: 'Показать сообщение, на которое ответил руководитель',
      onclick: (ev) => { if (ev && ev.preventDefault) ev.preventDefault(); revealMessage(q.messageId); },
    }, 'к сообщению') : null))));
  return h('section', {
    class: 'card req-side w36-decisions', id: 'w36-decisions', 'data-w36-decisions': '1',
    'aria-label': 'Нужно ваше решение',
  },
  h('div', { class: 'req-side__subhead small muted' },
    h('span', null, 'Нужно ваше решение'),
    h('span', { class: 'chip chip--warn w36-decisions__count tnum' }, String(questions.length))),
  h('p', { class: 'w36-decisions__hint small muted' },
    'Руководитель спрашивает это в ответе на ваши сообщения. Ответить можно «Сообщением по задаче» внизу страницы.'),
  list,
  rest > 0 ? h('p', { class: 'w36-decisions__rest small muted' },
    'Ещё вопросов: ' + rest + ' — они под сообщениями в диалоге.') : null);
}

/**
 * Точка на вкладке задачи, пока новый ответ не прочитан; `null` — всё видели.
 * @param {string} roomId
 * @param {string} rid
 * @returns {HTMLElement|null}
 */
export function reactionTabDot(roomId, rid) {
  if (!reactionUnread(roomId, rid)) return null;
  ensureCss(W36_REACTION_CSS);
  return h('span', {
    class: 'w36-tab-dot', 'data-w36-tab-dot': '1', role: 'img',
    'aria-label': 'Новый ответ руководителя — откройте задачу и диалог',
    title: 'Новый ответ руководителя: откройте задачу и «Диалог по задаче»',
  });
}

export default {
  W36_REACTION_CSS, REACTION_SEEN_EVENT, REACTION_CHANGED_EVENT, REACTION_STATES, REACTION_SEEN_KEY,
  QUESTION_KINDS, cleanQuestionText,
  reactionSteps, reactionModel, noteReactionDetail, reactionUnread, markReactionSeen,
  markReactionSeenIfOpen,
  unreadReactionCount, resetReactionStore, reactionBlock, fillReactionSlot,
  reactionQuestions, reactionQuestionsCard, reactionTabDot, revealDecisions, revealMessage,
};
