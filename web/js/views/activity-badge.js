/**
 * activity-badge.js — «что сейчас происходит с задачей» (волна 34, пакет C2; K3).
 *
 * Замечание Д77: после отправки сообщения человек не видел, что с его вводом
 * стало. Сервер отдаёт в детали задачи `activity` контракта K3:
 *
 *   activity: {state: "idle"|"working"|"waiting_human", label, steps_total,
 *              steps_done, since, cards: [{id, title, status}]}
 *
 * Компонент показывает цепочку «принято → руководитель работает → готово (vN)»,
 * число шагов, сколько идёт ожидание и какие карточки сейчас в работе. Сбой —
 * явная ошибка, а не молчание. Состояния нет (старая задача) — плашки нет.
 *
 * Неизвестное состояние рисуется как нерешаемое: без кнопок, без счётчиков —
 * только честный текст «состояние неизвестно».
 *
 * Чистые функции (`activityModel`, `elapsedLabel`, `chainOf`) проверяются Node.
 */

import { h } from '../util.js';
import { icon } from '../icons.js';
import { ensureCss } from '../ui.js';

/** Стили плашки — отдельным файлом (ensureCss дедуплицирует по href). */
export const ACTIVITY_CSS = 'css/activity-badge.css';

/** Подписи состояний работы. */
export const ACTIVITY_RU = {
  idle: { label: 'Свободно', hint: 'Работа сейчас не идёт', tone: 'muted', icon: 'check' },
  working: { label: 'Руководитель работает', hint: 'Идёт работа по задаче', tone: 'info', icon: 'sync' },
  waiting_human: { label: 'Ждёт вашего ответа', hint: 'Без вашего ответа работа не продолжится', tone: 'warn', icon: 'help' },
  failed: { label: 'Работа остановилась', hint: 'Идёт разбор причины', tone: 'danger', icon: 'error' },
};

/** Шаги цепочки «принято → работает → готово» — одни и те же слова на всех экранах. */
export const CHAIN_RU = ['принято', 'руководитель работает', 'готово'];

function num(v) {
  const n = Number(v);
  return isFinite(n) && n > 0 ? n : 0;
}

function txt(v, limit) {
  const s = String(v == null ? '' : v).replace(/\s+/g, ' ').trim();
  if (!s) return '';
  return limit && s.length > limit ? s.slice(0, limit - 1) + '…' : s;
}

/**
 * Сколько идёт ожидание: «меньше минуты», «2 мин», «1 ч 5 мин».
 * @param {number} since секунды эпохи
 * @param {number} [now] секунды эпохи
 * @returns {string}
 */
export function elapsedLabel(since, now) {
  const from = num(since);
  if (!from) return '';
  const to = num(now) || Math.floor(Date.now() / 1000);
  const sec = Math.max(0, to - from);
  if (sec < 60) return 'меньше минуты';
  const min = Math.floor(sec / 60);
  if (min < 60) return min + ' мин';
  const hours = Math.floor(min / 60);
  if (hours >= 24) {
    const days = Math.floor(hours / 24);
    const restH = hours % 24;
    const word = days % 10 === 1 && days % 100 !== 11 ? 'день'
      : (days % 10 >= 2 && days % 10 <= 4 && (days % 100 < 10 || days % 100 >= 20)) ? 'дня' : 'дней';
    return days + ' ' + word + (restH ? ' ' + restH + ' ч' : '');
  }
  const rest = min % 60;
  return rest ? hours + ' ч ' + rest + ' мин' : hours + ' ч';
}

/**
 * Вид состояния работы из данных сервера.
 * @param {object|null} activity поле `activity` детали задачи
 * @param {{now?: number, version?: number}} [opts]
 * @returns {{present:boolean, known:boolean, state:string, label:string, tone:string,
 *   icon:string, stepsTotal:number, stepsDone:number, since:number, cards:Array,
 *   failed:boolean, version:number, chain:Array<{key:string,label:string,state:string}>}}
 */
export function activityModel(activity, opts = {}) {
  const o = opts || {};
  const a = activity && typeof activity === 'object' ? activity : null;
  const base = {
    present: false, known: true, state: '', label: '', tone: 'muted', icon: 'clock',
    stepsTotal: 0, stepsDone: 0, since: 0, cards: [], failed: false,
    version: num(o.version), chain: [],
  };
  if (!a || !a.state) return base;

  const state = String(a.state || '').trim();
  const known = Object.prototype.hasOwnProperty.call(ACTIVITY_RU, state);
  const meta = known ? ACTIVITY_RU[state] : { label: 'Состояние работы неизвестно', tone: 'muted', icon: 'help' };
  const stepsTotal = num(a.steps_total);
  const stepsDone = Math.min(num(a.steps_done), stepsTotal || num(a.steps_done));
  const cards = (Array.isArray(a.cards) ? a.cards : [])
    .filter((c) => c && typeof c === 'object')
    .map((c) => ({ id: txt(c.id, 40), title: txt(c.title, 90), status: txt(c.status, 24) }));

  return {
    present: true,
    known,
    state,
    label: txt(a.label, 120) || meta.label,
    tone: meta.tone,
    icon: meta.icon,
    stepsTotal,
    stepsDone,
    since: num(a.since),
    cards,
    failed: state === 'failed' || (known && state !== 'working' && state !== 'waiting_human' && state !== 'idle'),
    version: num(o.version),
    chain: chainOf(state, known, num(o.version)),
  };
}

/**
 * Цепочка «принято → руководитель работает → готово (vN)»: что уже позади,
 * что сейчас и что впереди. Одно правило для плашки и для тестов.
 * @param {string} state
 * @param {boolean} known
 * @param {number} [version]
 * @returns {Array<{key:string,label:string,state:string}>}
 */
export function chainOf(state, known, version) {
  if (!known) return [];
  const v = num(version);
  const last = CHAIN_RU[2] + (v ? ' (v' + v + ')' : '');
  const labels = [CHAIN_RU[0], CHAIN_RU[1], last];
  if (state === 'idle') {
    return labels.map((label, i) => ({ key: 'step' + i, label, state: i === 2 ? 'current' : 'done' }));
  }
  if (state === 'working') {
    return labels.map((label, i) => ({ key: 'step' + i, label, state: i === 0 ? 'done' : i === 1 ? 'current' : 'todo' }));
  }
  if (state === 'waiting_human') {
    // Последний шаг ещё не наступил: называть его «готово» было бы неправдой.
    const waiting = ['принято', CHAIN_RU[1], 'ждёт вашего ответа'];
    return waiting.map((label, i) => ({ key: 'step' + i, label, state: i === 0 ? 'done' : i === 1 ? 'done' : 'wait' }));
  }
  return [];
}

/** Строка «шаг 2 из 5 · идёт 3 мин». */
export function progressText(model, now) {
  if (!model || !model.present) return '';
  const parts = [];
  // В готовой подписи сервера шаги уже названы словами — не повторяем число.
  const labelHasSteps = /шаг/i.test(String(model.label || ''));
  if (model.stepsTotal && !labelHasSteps) parts.push('шаг ' + (model.stepsDone || 0) + ' из ' + model.stepsTotal);
  if (model.state === 'working' && model.since) parts.push('идёт ' + elapsedLabel(model.since, now));
  if (model.state === 'waiting_human' && model.since) parts.push('ждёт ' + elapsedLabel(model.since, now));
  return parts.join(' · ');
}

/**
 * Прокрутить к блоку «Нужен ваш ответ» и подсветить его. Правило «без тупиков»:
 * плашка «Ждёт вашего ответа» ведёт туда, где можно ответить, а не молчит.
 * @param {Document} [doc]
 * @returns {boolean} нашли ли блок
 */
export function gotoQuestions(doc) {
  const d = doc || (typeof document !== 'undefined' ? document : null);
  if (!d || typeof d.querySelector !== 'function') return false;
  let host = null;
  try { host = d.querySelector('[data-questions]'); } catch { host = null; }
  if (!host && typeof d.getElementById === 'function') host = d.getElementById('questions');
  if (!host) return false;
  try {
    if (typeof host.scrollIntoView === 'function') host.scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch { /* без плавности */ }
  try {
    if (host.classList) {
      host.classList.add('is-flash');
      setTimeout(() => { try { host.classList.remove('is-flash'); } catch { /* узел уже другой */ } }, 1400);
    }
  } catch { /* подсветка вторична */ }
  return true;
}

/**
 * Плашка состояния работы.
 * @param {object|null} activity поле `activity` детали задачи
 * @param {{now?: number, version?: number, compact?: boolean}} [opts]
 * @returns {HTMLElement|null} null — показывать нечего (старая задача, свободно)
 */
export function activityBadge(activity, opts = {}) {
  const o = opts || {};
  const model = activityModel(activity, o);
  if (!model.present) return null;
  // Свободно и состояние известно — плашки нет: незачем занимать место.
  if (model.known && model.state === 'idle' && !model.cards.length) return null;

  ensureCss(ACTIVITY_CSS);
  const progress = progressText(model, o.now);

  const head = h('div', { class: 'req-act__head' },
    h('span', { class: 'req-act__mark' + (model.state === 'working' ? ' is-spinning' : '') },
      icon(model.icon, { size: 13 })),
    h('span', { class: 'req-act__label' }, model.label),
    progress ? h('span', { class: 'req-act__progress small muted' }, progress) : null);

  const kids = [head];

  // Правило «без тупиков»: у «ждёт вашего ответа» есть рабочий переход к вопросам.
  // Якорь `#questions` работает и без JS; с JS — плавная прокрутка и подсветка.
  if (model.known && model.state === 'waiting_human') {
    kids.push(h('div', { class: 'req-act__foot' },
      h('a', {
        class: 'btn btn--ghost btn--sm req-act__go',
        href: '#questions', 'data-action': 'activity-to-question',
        title: 'Открыть «Нужен ваш ответ»: там можно ответить на каждый вопрос',
        onclick: (event) => { if (gotoQuestions() && event && event.preventDefault) event.preventDefault(); },
      }, icon('arrow-right', { size: 11 }), 'Перейти к вопросу')));
  }

  if (model.known && model.chain.length) {
    kids.push(h('ol', { class: 'req-act__chain', 'aria-label': 'Как идёт работа' },
      model.chain.map((step) => h('li', {
        class: 'req-act__step req-act__step--' + step.state,
        'data-chain-state': step.state,
      }, h('span', { class: 'req-act__dot', 'aria-hidden': 'true' }),
        h('span', null, step.label)))));
  }

  if (model.stepsTotal) {
    const pct = Math.max(0, Math.min(100, Math.round(((model.stepsDone || 0) / model.stepsTotal) * 100)));
    kids.push(h('div', {
      class: 'req-act__bar', role: 'progressbar', 'aria-valuemin': '0',
      'aria-valuemax': String(model.stepsTotal), 'aria-valuenow': String(model.stepsDone || 0),
      title: 'Сделано шагов: ' + (model.stepsDone || 0) + ' из ' + model.stepsTotal,
    }, h('span', { class: 'req-act__bar-fill', style: 'width:' + pct + '%' })));
  }

  if (model.cards.length) {
    kids.push(h('div', { class: 'req-act__cards small muted' },
      'сейчас в работе: ',
      model.cards.slice(0, 3).map((card, i) => h('span', { class: 'req-act__card', title: card.status || null },
        (i ? ' · ' : '') + (card.title || card.id || 'карточка')))));
  }

  return h('div', {
    class: 'req-act req-act--' + (model.tone || 'muted'),
    role: 'status', 'aria-live': 'polite',
    'data-activity-state': model.state || 'unknown',
  }, kids);
}

export default { ACTIVITY_CSS, ACTIVITY_RU, activityModel, elapsedLabel, chainOf, progressText, gotoQuestions, activityBadge };
