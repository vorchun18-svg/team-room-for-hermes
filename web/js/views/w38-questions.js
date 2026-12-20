/**
 * w38-questions.js — блок «Ждёт вас: N» в ОСНОВНОМ поле задачи (Д101,
 * Д110, Д103, Д104, Д108, Д119).
 *
 * Почему отдельный файл: раньше вопросы и часть ожиданий жили в правой
 * колонке и наплывали на соседние блоки. Теперь это первый крупный блок
 * основного поля, и в нём — ВСЁ, что входит в `needs_you_count`:
 *   * вопросы — крупным шрифтом, с пояснением «зачем», вариантами и
 *     рекомендацией; автозакрытые — свёрнутой строкой с «Вернуть»;
 *   * решения руководителя в статусе «предложено» — принять / отклонить /
 *     обсудить;
 *   * шаги плана с `needs_you` — согласиться / прокомментировать / убрать;
 *   * заблокированные карточки — причина из карточки и ответы
 *     «Да, удалять» / «Нет» / «Свой ответ» (комментарий в карточку + unblock);
 *   * остановки по лимитам — «Сменить модель»;
 *   * разрешения агентам — рабочие кнопки решения;
 *   * действия владельцу вне системы — «Сделано».
 *
 * Число в заголовке — всегда серверный `needs_you_count.total`. Модуль чистый
 * в части адресов и тел (`questionActionPath`, `answerBodyForQuestion`,
 * `needDoneBody`, `cardAnswerPosts`) — проверяется node-тестами.
 */

import { h, timeAgo } from '../util.js';
import { icon } from '../icons.js';
import { ensureCss } from '../ui.js';
import { createSection, openSection } from './section-collapse.js';
import {
  questionsModel, needsItemsOf, waitingCountAll, waitingModel, waitingGroups,
  consentItemsOf, acceptedConsentLine, proposedAnswersOf,
  blockedYesLabel, limitExplain, closedAutoLine, normalizeQuestion,
  executorReasonOf, retryAfterFixBody, reassignReadyBody,
  importanceOf, leaderDecidedOf, leaderQueueOf, cleanVisibleText,
} from './w38-model.js';
import { personName } from './request-util.js';
import {
  detailButton, buildOneItemPanel, noteExpand, noteConsent, isDetailMode,
} from './w38-item-detail.js';

const enc = (s) => encodeURIComponent(String(s == null ? '' : s));

/** Адрес новых действий K3: «вернуть» и «закрыть по подсказке». */
export function questionActionPath(requestId, questionId, action) {
  const act = String(action || '') === 'reopen' ? 'reopen' : 'confirm-close';
  return '/api/requests/' + enc(requestId) + '/questions/' + enc(questionId) + '/' + act;
}

/** Тело ответа на вопрос: с вариантами — `answer_custom`, без них — `answer`. */
export function answerBodyForQuestion(question, text) {
  const q = question || {};
  const body = { question_id: String(q.id || ''), text: String(text == null ? '' : text) };
  const hasOptions = Array.isArray(q.options) && q.options.length > 0;
  body.action = hasOptions ? 'answer_custom' : 'answer';
  return body;
}

/** Тело клика по предложенному ответу: вариант вопроса — `answer_option`, иначе
 *  штатный ответ текстом (`answer_custom`/`answer`). «На ваше усмотрение» уходит
 *  владельческим текстом «на усмотрение руководителя». */
export function proposedAnswerBody(question, answer) {
  const q = question || {};
  const a = answer && typeof answer === 'object' ? answer : { text: String(answer || '') };
  const optionId = String(a.option_id || '').trim();
  const options = Array.isArray(q.options) ? q.options : [];
  const matched = optionId && options.some((o) => o && String(o.id) === optionId) ? optionId : '';
  if (matched) {
    return { action: 'answer_option', question_id: String(q.id || ''), option_id: matched };
  }
  const text = a.kind === 'discretion' || /на ваше усмотрение/i.test(String(a.text || ''))
    ? 'на усмотрение руководителя' : String(a.text || '');
  const body = { question_id: String(q.id || ''), text };
  body.action = options.length ? 'answer_custom' : 'answer';
  return body;
}

/** Тело кнопки «Вернуть» у строки «Принято, передано руководителю». */
export function consentUndoBody(item) {
  const it = item && typeof item === 'object' ? item : {};
  return { action: 'consent_undo', target: { kind: String(it.kind || ''), id: String(it.id || '') } };
}

/** Тело кнопки «Сделано» у пункта-действия K5 (снимает блокировку карточки). */
export function needDoneBody(item) {
  const it = item && typeof item === 'object' ? item : {};
  const cardId = String(it.card_id || '').trim();
  if (cardId) {
    return { action: 'unblock', task_id: cardId, item_id: String(it.id || ''), need_kind: String(it.kind || 'action') };
  }
  return null; // без карточки «Сделано» нечего снимать — кнопку не рисуем (нет мёртвой кнопки)
}

/**
 * Ответ на заблокированную карточку штатным путём: комментарий в карточку,
 * затем снятие блокировки (`comment` + `unblock`, как в сервере).
 * @param {string} cardId
 * @param {string} text
 * @returns {Array<object>}
 */
export function cardAnswerPosts(cardId, text) {
  const id = String(cardId || '').trim();
  const value = String(text == null ? '' : text).trim();
  if (!id || !value) return [];
  return [
    { action: 'comment', task_id: id, text: value },
    { action: 'unblock', task_id: id, text: value },
  ];
}

/** Раскрыть и прокрутить к блоку «Ждёт вас» (клик по бейджу в шапке). */
export function revealWaitingBlock(requestId, root) {
  const rid = String(requestId || '');
  let el = openSection(rid, 'w38-top');
  if (!el) {
    const doc = root || (typeof document !== 'undefined' ? document : null);
    el = doc && typeof doc.getElementById === 'function' ? doc.getElementById('questions') : null;
    if (el && el.classList && typeof el.classList.contains === 'function'
        && el.classList.contains('is-collapsed')) {
      const toggle = typeof el.querySelector === 'function' ? el.querySelector('.sec__toggle') : null;
      if (toggle && typeof toggle.click === 'function') toggle.click();
    }
  }
  if (!el) return null;
  try {
    if (typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  } catch { /* мини-DOM без прокрутки */ }
  try {
    if (el.classList && typeof el.classList.add === 'function') el.classList.add('w38-flash');
  } catch { /* не критично */ }
  return el;
}

function optionsOf(q) {
  return Array.isArray(q.options) ? q.options : [];
}

/** Защитный текст: null/undefined/пустое никогда не попадут в DOM строкой. */
export function textValue(value) {
  if (value === null || value === undefined || value === false || value === true) return '';
  const text = String(value);
  return text === 'null' || text === 'undefined' ? '' : text;
}

/** Добавить детей без «null»/«undefined»: нативный append(null) рисует строку «null». */
export function appendClean(el, ...children) {
  if (!el) return el;
  for (const child of children) {
    if (child === null || child === undefined || child === false || child === true) continue;
    if (Array.isArray(child)) {
      appendClean(el, ...child);
      continue;
    }
    if (typeof child === 'string' || typeof child === 'number' || typeof child === 'bigint') {
      const text = textValue(child);
      if (!text) continue;
      const doc = (typeof document !== 'undefined') ? document : null;
      if (doc && typeof doc.createTextNode === 'function') {
        el.appendChild(doc.createTextNode(text));
      } else if (typeof el.append === 'function') {
        el.append(text);
      }
      continue;
    }
    if (typeof child.nodeType === 'number') el.appendChild(child);
  }
  return el;
}

/** Три строки согласования: что предлагается / зачем / что будет при «да» и «нет». */
export function explainLinesOf(item) {
  const it = item && typeof item === 'object' ? item : {};
  const raw = it.raw && typeof it.raw === 'object' ? it.raw : {};
  const ex = (it.explain && typeof it.explain === 'object' ? it.explain : null)
    || (raw.explain && typeof raw.explain === 'object' ? raw.explain : null);
  const what = textValue((ex && ex.what) || it.what || raw.what || it.title || raw.text || '').trim();
  const why = textValue((ex && ex.why) || it.why || raw.why || '').trim();
  const consequence = textValue((ex && ex.consequence) || it.consequence || raw.consequence || '').trim();
  if (!what || !why || !consequence) return [];
  return [
    { key: 'what', label: 'Что предлагается', text: what },
    { key: 'why', label: 'Зачем', text: why },
    { key: 'consequence', label: 'Что будет, если согласиться / если нет', text: consequence },
  ];
}

export function explainNode(item) {
  const rows = explainLinesOf(item);
  if (!rows.length) return null;
  const box = h('div', { class: 'w38-explain', 'data-explain': '1' });
  for (const row of rows) {
    box.appendChild(h('div', { class: 'w38-explain__row', 'data-explain-row': row.key },
      h('span', { class: 'w38-explain__label' }, row.label + ': '),
      h('span', { class: 'w38-explain__text' }, row.text)));
  }
  return box;
}

/** Маленькая метка важности пункта с пояснением «почему» (1.17.0). */
export function importanceBadge(item) {
  const imp = importanceOf(item);
  if (!imp) return null;
  const label = imp.label || ({ routine: 'простое', medium: 'среднее',
    important: 'важное', critical: 'необратимое' }[imp.level] || imp.level);
  const why = imp.why || '';
  const undone = imp.undone || /пересмотр/i.test(String(imp.review_state || ''));
  const title = 'Важность: ' + label + (why ? '. Почему: ' + why : '')
    + (undone ? '. Статус: пересмотреть (возвращено вам)' : '');
  return h('span', {
    class: 'w38-imp w38-imp--' + imp.level + (undone ? ' w38-imp--review' : ''),
    'data-importance': imp.level, 'data-importance-why': why,
    'data-review-state': undone ? 'пересмотреть' : '',
    title, 'aria-label': title,
  }, label + (undone ? ' · пересмотреть' : ''));
}

/** Тело кнопки «Изменить» в блоке «Решил руководитель»: вернуть владельцу. */
export function leaderUndoBody(item) {
  const it = item && typeof item === 'object' ? item : {};
  const undo = it.undo && typeof it.undo === 'object' ? it.undo : null;
  const target = undo && undo.target && typeof undo.target === 'object'
    ? undo.target : { kind: String(it.kind || ''), id: String(it.id || '') };
  return { action: 'leader_undo', target: { kind: String(target.kind || it.kind || ''),
    id: String(target.id || it.id || '') } };
}

export function buildQuestionsBlock(detail, deps = {}) {
  const d = detail && typeof detail === 'object' ? detail : {};
  const o = deps || {};
  ensureCss('css/w38.css');
  const rid = String(o.requestId || d.id || '');
  const api = o.api || null;
  const toast = typeof o.toast === 'function' ? o.toast : () => {};
  const refresh = typeof o.refresh === 'function' ? o.refresh : () => Promise.resolve();
  const keep = o.keepValues instanceof Map ? o.keepValues : new Map();
  const room = o.room || null;

  const model = questionsModel(d);
  const wait = waitingModel(d);
  const groups = waitingGroups(d);
  const totalWaiting = waitingCountAll(d);
  const accepted = consentItemsOf(d);
  const openQs = wait.items.filter((it) => it.kind === 'question').map((it) => it.question);
  const closedAuto = model.closedAuto;
  const waitItems = wait.items;
  const hasLeader = leaderDecidedOf(d).length > 0 || leaderQueueOf(d).count > 0;
  if (!waitItems.length && !closedAuto.length && totalWaiting === 0 && !accepted.length
      && !hasLeader) return null;

  async function post(path, body, okText) {
    if (!api || typeof api.post !== 'function') {
      toast('Нет связи с приложением — действие не отправлено', 'danger');
      return null;
    }
    try {
      const res = await api.post(path, body || {});
      if (okText) toast(okText, 'ok');
      await refresh({ force: true, quiet: true });
      return res;
    } catch (err) {
      toast((err && err.message) || 'Не удалось выполнить действие', 'danger');
      return null;
    }
  }

  async function answerOption(q, option, btn) {
    if (!q || !option || !option.id || !api) return;
    if (btn) btn.disabled = true;
    try {
      await post('/api/requests/' + enc(rid) + '/actions', {
        action: 'answer_option', question_id: String(q.id || ''), option_id: String(option.id || ''),
      }, 'Ответ отправлен: ' + String(option.label || ''));
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  /** Клик по предложенному ответу (1.15.2): штатный путь ответа с цепочкой. */
  async function answerProposed(q, answer, btn) {
    if (!q || !answer || !api) return;
    if (btn) btn.disabled = true;
    try {
      await post('/api/requests/' + enc(rid) + '/actions', proposedAnswerBody(q, answer),
        'Ответ отправлен: ' + String(answer.text || ''));
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function answerCustom(q, ta, btn) {
    const text = String((ta && ta.value) || '').trim();
    if (!text) {
      toast('Напишите ответ или выберите вариант', 'warn');
      if (ta && typeof ta.focus === 'function') ta.focus();
      return;
    }
    const key = 'w38q:' + rid + ':' + String(q.id || '');
    if (btn) btn.disabled = true;
    try {
      const res = await post('/api/requests/' + enc(rid) + '/actions', answerBodyForQuestion(q, text),
        'Ответ отправлен — руководитель увидит его у вопроса');
      if (res) keep.delete(key);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  /** Ручное «Не актуально» / «Это не вопрос»; при blocked-карточке покажем предупреждение. */
  async function dismissQuestion(q, mode, btn) {
    if (!q || !q.id) return;
    const body = mode === 'not-question'
      ? { action: 'question_dismiss', question_id: String(q.id) }
      : { action: 'dismiss', target: { kind: 'question', id: String(q.id) } };
    if (btn) btn.disabled = true;
    try {
      const res = await post('/api/requests/' + enc(rid) + '/actions', body,
        mode === 'not-question' ? 'Убрали: это не вопрос'
          : 'Вопрос убран — вернуть можно в «Закрытые»');
      if (res && res.warning) toast(String(res.warning), 'warn');
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  /** Плашка лимита или действие владельцу вне системы (K5). */
  function needsCard(item) {
    const isLimit = item.kind === 'limit';
    const box = h('div', {
      class: ['w38-need', isLimit ? 'w38-need--limit' : 'w38-need--action'],
      'data-wait-kind': isLimit ? 'limit' : 'action',
      'data-need-kind': item.kind, 'data-need-id': item.id || '',
      'data-card-id': item.card_id || '',
    });
    const title = isLimit
      ? (item.title || (item.profile ? item.profile + ' остановлен: кончился лимит провайдера ' + (item.provider || '') : 'Участник остановлен: кончился лимит'))
      : (item.title || 'Нужно ваше действие');
    box.appendChild(h('div', { class: 'w38-need__title' }, title));
    const impNeed = importanceBadge(item);
    if (impNeed) box.appendChild(impNeed);
    const explain = isLimit
      ? (item.instruction || limitExplain(item))
      : item.instruction;
    if (explain) box.appendChild(h('div', { class: 'w38-need__instruction', title: explain }, explain));
    const metaBits = [];
    if (isLimit) {
      if (item.model) metaBits.push('модель: ' + item.model);
      if (item.provider) metaBits.push('провайдер: ' + item.provider);
      if (item.profile) metaBits.push('участник: ' + item.profile);
    } else {
      metaBits.push('кто снимает: ' + (item.who === 'owner' ? 'вы (владелец)' : (item.who || 'вы (владелец)')));
      if (item.profile) metaBits.push('участник: ' + item.profile);
    }
    if (metaBits.length) box.appendChild(h('div', { class: 'w38-need__meta' }, metaBits.join(' · ')));
    const acts = h('div', { class: 'w38-need__acts' });
    if (isLimit && item.change_model !== false) {
      const btn = h('button', {
        type: 'button', class: 'btn btn--secondary btn--sm', 'data-action': 'need-change-model',
        title: 'Выбрать другую модель участнику — карточка продолжится на ней',
      }, icon('dashboard', { size: 12 }), 'Сменить модель');
      btn.addEventListener('click', async () => {
        if (!api) { toast('Нет связи с приложением', 'danger'); return; }
        try {
          const mod = await import('./model-guard.js');
          if (mod && typeof mod.openCardModelDialog === 'function') {
            const ok = await mod.openCardModelDialog({
              api, room, toast,
            }, {
              requestId: rid,
              taskId: item.card_id || '',
              title: title,
              current: { model: item.model || '', provider: item.provider || '' },
              onDone: () => refresh({ force: true, quiet: true }),
            });
            if (ok) toast('Модель изменена — карточка продолжится', 'ok');
          } else {
            toast('Окно смены модели недоступно — откройте карточку задачи', 'warn');
          }
        } catch (err) {
          toast((err && err.message) || 'Не удалось открыть окно смены модели', 'danger');
        }
      });
      acts.appendChild(btn);
    }
    if (!isLimit && item.done_button !== false && needDoneBody(item)) {
      const btn = h('button', {
        type: 'button', class: 'btn btn--primary btn--sm', 'data-action': 'need-done',
        title: 'Отметить, что действие выполнено, — блокировка снимется',
      }, icon('check', { size: 12 }), 'Сделано');
      btn.addEventListener('click', async () => {
        if (btn.disabled) return;
        btn.disabled = true;
        try {
          await post('/api/requests/' + enc(rid) + '/actions', needDoneBody(item),
            'Отмечено: сделано — карточка продолжится');
        } finally {
          btn.disabled = false;
        }
      });
      acts.appendChild(btn);
    }
    if (item.card_id) {
      const href = '#/room/' + enc(o.roomId || d.room || '') + '/request/' + enc(item.card_id);
      acts.appendChild(h('a', {
        class: 'btn btn--ghost btn--sm', href: href,
        title: 'Открыть карточку, которая ждёт действия',
      }, icon('arrow-right', { size: 12 }), 'Открыть карточку'));
    }
    box.appendChild(acts);
    return box;
  }

  /** Заблокированная карточка: причина из карточки + «Да» / «Нет» / свой ответ. */
  function blockedCard(item) {
    const box = h('div', {
      class: 'w38-need w38-need--blocked',
      'data-wait-kind': 'blocked', 'data-need-id': item.id || '',
      'data-card-id': item.card_id || '',
    });
    const exec = executorReasonOf(item);
    if (exec) {
      // 1.15.3: «исполнитель не запускается» — вместо «Да/Сделано» честная
      // причина и две кнопки: передать готовому участнику или повторить после
      // исправления (сервер не запустит работу, пока причина не устранена).
      box.setAttribute('data-executor-not-starting', '1');
      box.appendChild(h('div', { class: 'w38-need__title' }, item.title || 'Исполнитель не запускается'));
      const reasonLine = 'Причина: ' + exec.reason;
      box.appendChild(h('div', { class: 'w38-need__instruction', 'data-block-reason': '1', title: reasonLine }, reasonLine));
      if (exec.what) {
        box.appendChild(h('div', { class: 'w38-need__meta w38-need__fix', 'data-executor-fix': '1' }, exec.what));
      }
      const meta = [];
      if (item.assignee) meta.push('участник: ' + item.assignee);
      meta.push('ждёт вашего выбора · кто снимает: вы (владелец)');
      box.appendChild(h('div', { class: 'w38-need__meta' }, meta.join(' · ')));
      const acts = h('div', { class: 'w38-need__acts' });
      const select = h('select', {
        class: 'select w38-need__select', 'data-action': 'wait-blocked-profile',
        'aria-label': 'Кому передать карточку',
      });
      if (!exec.profiles.length) {
        const empty = h('option', { value: '' }, 'Нет готовых участников');
        empty.disabled = true;
        empty.selected = true;
        select.appendChild(empty);
      } else {
        for (const person of exec.profiles) {
          select.appendChild(h('option', { value: person.profile }, person.label || person.profile));
        }
      }
      const reassign = h('button', {
        type: 'button', class: 'btn btn--primary btn--sm', 'data-action': 'wait-blocked-reassign',
        title: 'Передать карточку участнику с готовым профилем и снять паузу',
      }, icon('person-add', { size: 12 }), 'Передать другому исполнителю');
      reassign.addEventListener('click', async () => {
        if (reassign.disabled) return;
        const profile = String(select.value || '').trim();
        if (!profile) { toast('Выберите участника с готовым профилем', 'warn'); return; }
        const body = reassignReadyBody(item, profile);
        if (!body) return;
        reassign.disabled = true;
        try {
          await post('/api/requests/' + enc(rid) + '/actions', body, 'Карточка передана: ' + profile);
        } finally { reassign.disabled = false; }
      });
      const retry = h('button', {
        type: 'button', class: 'btn btn--secondary btn--sm', 'data-action': 'wait-blocked-retry-fix',
        title: 'Повторить запуск, только если причина устранена',
      }, icon('history', { size: 12 }), 'Повторить после исправления');
      retry.addEventListener('click', async () => {
        if (retry.disabled) return;
        const body = retryAfterFixBody(item);
        if (!body) return;
        retry.disabled = true;
        try {
          await post('/api/requests/' + enc(rid) + '/actions', body, 'Карточка перезапущена');
        } finally { retry.disabled = false; }
      });
      acts.appendChild(select);
      acts.appendChild(reassign);
      acts.appendChild(retry);
      if (item.card_id) {
        const href = '#/room/' + enc(o.roomId || d.room || '') + '/request/' + enc(item.card_id);
        acts.appendChild(h('a', {
          class: 'btn btn--ghost btn--sm', href,
          title: 'Открыть карточку, которая ждёт вашего решения',
        }, icon('arrow-right', { size: 12 }), 'Открыть карточку'));
      }
      box.appendChild(acts);
      return box;
    }
    box.appendChild(h('div', { class: 'w38-need__title' }, item.title || 'Заблокированная задача'));
    const impBlocked = importanceBadge(item);
    if (impBlocked) box.appendChild(impBlocked);
    const reason = item.instruction || 'Карточка остановлена и ждёт вашего ответа.';
    box.appendChild(h('div', { class: 'w38-need__instruction', 'data-block-reason': '1', title: reason }, reason));
    const meta = [];
    if (item.assignee) meta.push('участник: ' + item.assignee);
    meta.push('ждёт вашего ответа · кто снимает: вы (владелец)');
    box.appendChild(h('div', { class: 'w38-need__meta' }, meta.join(' · ')));

    async function sendAnswer(text) {
      const value = String(text || '').trim();
      if (!value) { toast('Напишите свой ответ', 'warn'); return false; }
      const bodies = cardAnswerPosts(item.card_id || item.id, value);
      if (!bodies.length) { toast('Не у кого спросить: карточка не указана', 'danger'); return false; }
      if (!api || typeof api.post !== 'function') {
        toast('Нет связи с приложением — действие не отправлено', 'danger');
        return false;
      }
      try {
        for (const body of bodies) {
          await api.post('/api/requests/' + enc(rid) + '/actions', body);
        }
        toast('Ответ отправлен в карточку — блокировка снята', 'ok');
        await refresh({ force: true, quiet: true });
        return true;
      } catch (err) {
        toast((err && err.message) || 'Не удалось отправить ответ в карточку', 'danger');
        return false;
      }
    }

    const acts = h('div', { class: 'w38-need__acts' });
    const yes = h('button', {
      type: 'button', class: 'btn btn--primary btn--sm', 'data-action': 'wait-blocked-yes',
      title: 'Ответить карточке «да» и снять блокировку',
    }, icon('check', { size: 12 }), item.yes_label || blockedYesLabel(item));
    yes.addEventListener('click', async () => {
      if (yes.disabled) return;
      yes.disabled = true;
      try { await sendAnswer(item.yes_label || blockedYesLabel(item)); } finally { yes.disabled = false; }
    });
    const no = h('button', {
      type: 'button', class: 'btn btn--secondary btn--sm', 'data-action': 'wait-blocked-no',
      title: 'Ответить карточке «нет» и снять блокировку',
    }, item.no_label || 'Нет');
    no.addEventListener('click', async () => {
      if (no.disabled) return;
      no.disabled = true;
      try { await sendAnswer(item.no_label || 'Нет'); } finally { no.disabled = false; }
    });
    acts.appendChild(yes);
    acts.appendChild(no);
    if (item.card_id) {
      const href = '#/room/' + enc(o.roomId || d.room || '') + '/request/' + enc(item.card_id);
      acts.appendChild(h('a', {
        class: 'btn btn--ghost btn--sm', href,
        title: 'Открыть карточку, которая ждёт ответа',
      }, icon('arrow-right', { size: 12 }), 'Открыть карточку'));
    }
    box.appendChild(acts);

    if (item.custom_answer !== false) {
      const key = 'w38b:' + rid + ':' + String(item.card_id || item.id || '');
      const ta = h('textarea', {
        class: 'textarea w38-q__input w38-need__input', rows: '2', maxlength: '4000',
        'aria-label': 'Свой ответ карточке: ' + String(item.title || ''),
        placeholder: 'Свой ответ: что сделать с карточкой',
        'data-field-hint': 'Ответ уйдёт в карточку и снимет блокировку.',
      });
      try {
        const remembered = keep.get(key);
        if (remembered) ta.value = String(remembered);
      } catch { /* нет памяти — пустое поле */ }
      ta.addEventListener('input', () => {
        try { keep.set(key, String(ta.value || '')); } catch { /* ignore */ }
      });
      const send = h('button', {
        type: 'button', class: 'btn btn--secondary btn--sm', 'data-action': 'wait-blocked-custom',
        title: 'Отправить свой ответ в карточку и снять блокировку',
      }, icon('send', { size: 12 }), 'Свой ответ');
      send.addEventListener('click', async () => {
        if (send.disabled) return;
        send.disabled = true;
        try {
          const ok = await sendAnswer(ta.value);
          if (ok) { keep.delete(key); ta.value = ''; }
        } finally { send.disabled = false; }
      });
      box.appendChild(h('div', { class: 'w38-q__form' }, ta, h('div', { class: 'w38-q__actions' }, send)));
    }
    return box;
  }

  function suspectNode(item) {
    const s = item && item.suspect && typeof item.suspect === 'object' ? item.suspect : null;
    if (!s) return null;
    const line = String(s.line || ('Похоже, вы уже согласовывали это'
      + (s.at ? ' ' + new Date(Number(s.at) * 1000).toLocaleDateString('ru-RU') : '')
      + (s.text ? ': «' + s.text + '»' : '') + '. Если это другое — согласуйте ещё раз.')).trim();
    return h('div', { class: 'w38-gate-suspect', 'data-gate-suspect': '1', role: 'note' },
      icon('info', { size: 13 }), h('span', null, line));
  }

  function duplicatesNode(item) {
    const links = item && Array.isArray(item.linked_duplicates) ? item.linked_duplicates : [];
    if (!links.length) return null;
    const text = links.map((x) => String((x && (x.text || x.id)) || '')).filter(Boolean).join('; ');
    return h('div', { class: 'w38-need__meta w38-gate-dup', 'data-duplicates': String(links.length) },
      'То же, что основной пункт' + (text ? ': ' + text : ''));
  }

  /** Решение руководителя в статусе «предложено». */
  function decisionCard(item) {
    const box = h('div', {
      class: 'w38-need w38-need--decision',
      'data-wait-kind': 'decision', 'data-need-id': item.id || '',
    });
    box.appendChild(h('div', { class: 'w38-need__title' }, 'Решение ждёт вашего слова: ' + (item.title || '')));
    const impDec = importanceBadge(item);
    if (impDec) box.appendChild(impDec);
    const explainD = explainNode(item);
    if (explainD) box.appendChild(explainD);
    if (item.instruction) {
      box.appendChild(h('div', { class: 'w38-need__instruction' }, item.instruction));
    }
    const suspect = suspectNode(item);
    if (suspect) box.appendChild(suspect);
    const dups = duplicatesNode(item);
    if (dups) box.appendChild(dups);
    const acts = h('div', { class: 'w38-need__acts' });
    async function decide(outcome, text) {
      const body = { action: 'decision', decision_id: item.id, decision: outcome };
      if (text) body.text = text;
      return post('/api/requests/' + enc(rid) + '/actions', body,
        outcome === 'accept' ? 'Решение принято — руководитель увидит ответ'
          : outcome === 'reject' ? 'Решение отклонено — руководитель увидит ответ'
            : 'Обсуждение отправлено руководителю');
    }
    const accept = h('button', {
      type: 'button', class: 'btn btn--primary btn--sm', 'data-action': 'wait-decision-accept',
    }, 'Принять');
    accept.addEventListener('click', async () => {
      if (accept.disabled) return;
      accept.disabled = true;
      try { await decide('accept'); } finally { accept.disabled = false; }
    });
    const reject = h('button', {
      type: 'button', class: 'btn btn--secondary btn--sm', 'data-action': 'wait-decision-reject',
    }, 'Отклонить');
    reject.addEventListener('click', async () => {
      if (reject.disabled) return;
      reject.disabled = true;
      try { await decide('reject'); } finally { reject.disabled = false; }
    });
    acts.appendChild(accept);
    acts.appendChild(reject);
    box.appendChild(acts);

    const key = 'w38d:' + rid + ':' + String(item.id || '');
    const ta = h('textarea', {
      class: 'textarea w38-q__input w38-need__input', rows: '2', maxlength: '4000',
      'aria-label': 'Что обсудить или что предложить вместо: ' + String(item.title || ''),
      placeholder: 'Что обсудить или что предложить вместо…',
    });
    try { const v = keep.get(key); if (v) ta.value = String(v); } catch { /* ignore */ }
    ta.addEventListener('input', () => { try { keep.set(key, String(ta.value || '')); } catch { /* ignore */ } });
    const discuss = h('button', {
      type: 'button', class: 'btn btn--secondary btn--sm', 'data-action': 'wait-decision-discuss',
      title: 'Отправить комментарий к решению — оно останется за вами',
    }, icon('comment', { size: 12 }), 'Обсудить');
    discuss.addEventListener('click', async () => {
      const text = String(ta.value || '').trim();
      if (!text) { toast('Напишите, что обсудить', 'warn'); if (ta.focus) ta.focus(); return; }
      if (discuss.disabled) return;
      discuss.disabled = true;
      try {
        const res = await decide('discuss', text);
        if (res) { keep.delete(key); ta.value = ''; }
      } finally { discuss.disabled = false; }
    });
    box.appendChild(h('div', { class: 'w38-q__form' }, ta, h('div', { class: 'w38-q__actions' }, discuss)));
    return box;
  }

  /** Шаг плана с needs_you: «Согласен» / комментарий / «Не актуально». */
  function stepCard(item) {
    const box = h('div', {
      class: 'w38-need w38-need--step',
      'data-wait-kind': 'step', 'data-need-id': item.id || '',
    });
    box.appendChild(h('div', { class: 'w38-need__title' }, item.title || 'Шаг плана'));
    const impStep = importanceBadge(item);
    if (impStep) box.appendChild(impStep);
    const explainS = explainNode(item);
    if (explainS) box.appendChild(explainS);
    box.appendChild(h('div', { class: 'w38-need__instruction' },
      item.instruction || 'Шаг плана ждёт вашего решения: согласитесь, прокомментируйте или уберите его.'));
    if (item.linked_question && item.linked_question.text) {
      box.appendChild(h('div', { class: 'w38-need__meta', 'data-step-question': item.linked_question.id || '' },
        'Вопрос к шагу: ' + String(item.linked_question.text)));
    }
    if (item.no_reply_note) {
      box.appendChild(h('div', { class: 'w38-need__meta w38-no-reply', 'data-no-reply': '1' },
        icon('warning', { size: 12 }), h('span', null, String(item.no_reply_note))));
    }
    const suspect = suspectNode(item);
    if (suspect) box.appendChild(suspect);
    const dups = duplicatesNode(item);
    if (dups) box.appendChild(dups);
    const acts = h('div', { class: 'w38-need__acts' });
    const agree = h('button', {
      type: 'button', class: 'btn btn--primary btn--sm', 'data-action': 'wait-step-agree',
      title: 'Согласиться с шагом — руководитель увидит ваш ответ',
    }, icon('check', { size: 12 }), 'Согласен');
    agree.addEventListener('click', async () => {
      if (agree.disabled) return;
      agree.disabled = true;
      try {
        await post('/api/requests/' + enc(rid) + '/actions',
          { action: 'step_agree', step_id: item.id }, 'Согласовано — руководитель увидит ответ');
      } finally { agree.disabled = false; }
    });
    const drop = h('button', {
      type: 'button', class: 'btn btn--secondary btn--sm', 'data-action': 'wait-step-dismiss',
      title: 'Убрать шаг: он уйдёт из плана, руководитель увидит ваш ответ',
    }, icon('circle-x', { size: 12 }), 'Не актуально');
    drop.addEventListener('click', async () => {
      if (drop.disabled) return;
      drop.disabled = true;
      try {
        await post('/api/requests/' + enc(rid) + '/actions',
          { action: 'dismiss', target: { kind: 'step', id: item.id } }, 'Шаг убран — руководитель увидит ответ');
      } finally { drop.disabled = false; }
    });
    acts.appendChild(agree);
    acts.appendChild(drop);
    box.appendChild(acts);

    const key = 'w38s:' + rid + ':' + String(item.id || '');
    const ta = h('textarea', {
      class: 'textarea w38-q__input w38-need__input', rows: '2', maxlength: '4000',
      'aria-label': 'Комментарий к шагу: ' + String(item.title || ''),
      placeholder: 'Комментарий к шагу: что поправить или уточнить',
    });
    try { const v = keep.get(key); if (v) ta.value = String(v); } catch { /* ignore */ }
    ta.addEventListener('input', () => { try { keep.set(key, String(ta.value || '')); } catch { /* ignore */ } });
    const send = h('button', {
      type: 'button', class: 'btn btn--secondary btn--sm', 'data-action': 'wait-step-comment',
      title: 'Отправить комментарий к шагу руководителю',
    }, icon('comment', { size: 12 }), 'Прокомментировать');
    send.addEventListener('click', async () => {
      const text = String(ta.value || '').trim();
      if (!text) { toast('Напишите комментарий к шагу', 'warn'); if (ta.focus) ta.focus(); return; }
      if (send.disabled) return;
      send.disabled = true;
      try {
        const res = await post('/api/requests/' + enc(rid) + '/actions',
          { action: 'step_comment', step_id: item.id, text }, 'Комментарий отправлен руководителю');
        if (res) { keep.delete(key); ta.value = ''; }
      } finally { send.disabled = false; }
    });
    box.appendChild(h('div', { class: 'w38-q__form' }, ta, h('div', { class: 'w38-q__actions' }, send)));
    return box;
  }

  /** Разрешение агента: рабочие кнопки из actions[] (один раз / всегда / запретить). */
  function approvalCard(item) {
    const box = h('div', {
      class: 'w38-need w38-need--approval',
      'data-wait-kind': 'approval', 'data-need-id': item.id || '',
    });
    box.appendChild(h('div', { class: 'w38-need__title' }, item.title || 'Разрешение участнику'));
    const impAppr = importanceBadge(item);
    if (impAppr) box.appendChild(impAppr);
    const explainA = explainNode(item);
    if (explainA) box.appendChild(explainA);
    if (item.instruction) box.appendChild(h('div', { class: 'w38-need__instruction' }, item.instruction));
    if (item.profile) box.appendChild(h('div', { class: 'w38-need__meta' }, 'участник: ' + item.profile));
    const suspect = suspectNode(item);
    if (suspect) box.appendChild(suspect);
    const dups = duplicatesNode(item);
    if (dups) box.appendChild(dups);
    const acts = h('div', { class: 'w38-need__acts' });
    const actions = Array.isArray(item.actions) && item.actions.length ? item.actions
      : [{ id: 'once', label: 'Разрешить один раз' }, { id: 'always', label: 'Разрешать всегда' },
        { id: 'deny', label: 'Запретить' }];
    for (const action of actions) {
      const aid = String((action && action.id) || '');
      if (!aid) continue;
      const label = String((action && (action.label || action.hint)) || aid);
      const btn = h('button', {
        type: 'button',
        class: 'btn btn--sm ' + (aid === 'deny' || aid === 'dismiss' ? 'btn--secondary' : 'btn--primary'),
        'data-action': 'wait-approval-' + aid,
        title: String((action && action.hint) || ''),
      }, label);
      btn.addEventListener('click', async () => {
        if (btn.disabled) return;
        btn.disabled = true;
        try {
          const body = aid === 'dismiss'
            ? { action: 'dismiss', target: { kind: 'approval', id: item.id } }
            : { action: 'approval', approval_id: item.id, decision: aid };
          await post('/api/requests/' + enc(rid) + '/actions', body,
            aid === 'deny' ? 'Запрещено' : aid === 'dismiss' ? 'Пункт снят' : 'Разрешение выдано');
        } finally { btn.disabled = false; }
      });
      acts.appendChild(btn);
    }
    box.appendChild(acts);
    return box;
  }

  function questionCard(q) {
    const card = h('article', {
      class: ['w38-q', q.blocking ? 'w38-q--blocking' : ''],
      'data-wait-kind': 'question',
      'data-question-id': q.id, 'data-question': q.id,
      'data-blocking': q.blocking ? '1' : '0',
    });
    const top = h('div', { class: 'w38-q__top' },
      q.blocking
        ? h('span', { class: 'chip chip--warn', title: 'Без ответа на этот вопрос работа стоит' }, 'Блокирует работу')
        : h('span', { class: 'chip chip--muted' }, 'Можно ответить позже'),
      q.from ? h('span', { class: 'chip chip--outline', title: 'Кто спрашивает' }, personName(q.from) || q.from) : null,
      q.source ? h('span', { class: 'chip chip--muted', title: 'Откуда вопрос' },
        q.source === 'card' ? 'из карточки' : (q.source === 'candidate' ? 'из сообщения руководителя' : String(q.source))) : null,
      importanceBadge(q));
    const text = h('p', { class: 'w38-q__text' }, q.text);
    const why = q.why
      ? h('div', { class: 'w38-q__why', 'data-question-why': '1' }, 'Зачем это нужно: ' + q.why)
      : null;
    const rec = q.recommendation
      ? h('div', { class: 'w38-q__rec', 'data-question-rec': '1' },
        icon('lightbulb', { size: 13 }), h('span', null, 'Рекомендация: ' + q.recommendation))
      : null;
    const options = optionsOf(q);
    const proposed = Array.isArray(q.proposed_answers) && q.proposed_answers.length
      ? q.proposed_answers : proposedAnswersOf(q);
    let optionsBox = null;
    let discretion = null;
    if (proposed.length) {
      const rows = proposed.filter((answer) => answer && answer.kind !== 'discretion'
        && !/^на ваше усмотрение/i.test(String(answer.text || '')));
      if (rows.length) {
        optionsBox = h('div', { class: 'w38-q__options', role: 'group', 'aria-label': 'Предложенные ответы',
          'data-proposed-count': String(rows.length) });
        for (const answer of rows) {
          const btn = h('button', {
            type: 'button',
            class: 'btn btn--sm w38-q__option w38-q__proposed'
              + (answer.recommended ? ' w38-q__option--rec w38-q__proposed--rec btn--primary' : ' btn--secondary'),
            'data-action': 'answer-proposed', 'data-proposed-id': answer.id || '',
            'data-recommended': answer.recommended ? '1' : '0',
            title: answer.why || (answer.recommended ? 'Рекомендуемый ответ' : 'Ответить этим вариантом'),
          }, h('span', { class: 'w38-q__option-label' }, textValue(answer.text)),
          answer.recommended ? h('span', { class: 'w38-q__option-rec' }, 'рекомендуется') : null);
          btn.addEventListener('click', () => answerProposed(q, answer, btn));
          optionsBox.appendChild(btn);
        }
      }
      discretion = proposed.find((x) => x && (x.kind === 'discretion'
        || /^на ваше усмотрение/i.test(String(x.text || '')))) || null;
    } else if (options.length) {
      optionsBox = h('div', { class: 'w38-q__options', role: 'group', 'aria-label': 'Варианты ответа' });
      for (const option of options) {
        const btn = h('button', {
          type: 'button', class: 'btn btn--secondary btn--sm w38-q__option',
          'data-action': 'answer-option', 'data-option-id': option.id,
          title: option.recommended ? 'Рекомендуемый вариант' : 'Ответить этим вариантом',
        }, h('span', { class: 'w38-q__option-label' }, textValue(option.label)),
        option.recommended ? h('span', { class: 'w38-q__option-rec' }, 'рекомендуем') : null);
        btn.addEventListener('click', () => answerOption(q, option, btn));
        optionsBox.appendChild(btn);
      }
    }
    const key = 'w38q:' + rid + ':' + String(q.id || '');
    const ta = h('textarea', {
      class: 'textarea w38-q__input', rows: '2', maxlength: '4000',
      'aria-label': 'Свой вариант ответа: ' + q.text,
      placeholder: 'Свой вариант',
      'data-field-hint': 'Ответ уйдёт руководителю и всем, кто задал тот же вопрос.',
    });
    try {
      const remembered = keep.get(key);
      if (remembered) ta.value = String(remembered);
    } catch { /* нет памяти — пустое поле */ }
    ta.addEventListener('input', () => {
      try { keep.set(key, String(ta.value || '')); } catch { /* ignore */ }
    });
    const send = h('button', {
      type: 'button', class: 'btn btn--primary btn--sm', 'data-action': 'answer-question',
      title: 'Отправить ответ руководителю',
    }, icon('send', { size: 12 }), 'Ответить');
    send.addEventListener('click', () => answerCustom(q, ta, send));
    const staleBtn = h('button', {
      type: 'button', class: 'btn btn--ghost btn--sm w38-q__stale', 'data-action': 'question-stale',
      title: 'Убрать вопрос из «Вопросов и одобрений», не отвечая; вернуть можно в «Закрытые»',
    }, icon('circle-x', { size: 12 }), 'Не актуально');
    staleBtn.addEventListener('click', () => dismissQuestion(q, 'stale', staleBtn));
    const notQBtn = q.source === 'candidate'
      ? h('button', {
        type: 'button', class: 'btn btn--ghost btn--sm w38-q__not-question', 'data-action': 'question-not-question',
        title: 'Это не вопрос — убрать из «Вопросов и одобрений»',
      }, icon('circle-slash', { size: 12 }), 'Это не вопрос')
      : null;
    if (notQBtn) notQBtn.addEventListener('click', () => dismissQuestion(q, 'not-question', notQBtn));
    const formActions = h('div', { class: 'w38-q__actions' }, send, staleBtn, notQBtn);
    const formChildren = [h('label', { class: 'w38-q__label small muted', 'data-own-label': '1' }, 'Свой вариант'), ta, formActions];
    if (discretion) {
      const dbtn = h('button', {
        type: 'button', class: 'btn btn--secondary btn--sm w38-q__discretion',
        'data-action': 'answer-discretion', 'data-proposed-id': discretion.id || 'discretion',
        title: discretion.why || 'Доверить выбор руководителю — он решит сам',
      }, icon('send', { size: 12 }), h('span', { class: 'w38-q__option-label' }, 'На ваше усмотрение, действуйте'));
      dbtn.addEventListener('click', () => answerProposed(q, discretion, dbtn));
      formChildren.splice(0, 0, h('div', { class: 'w38-q__own-variant', 'data-own-variant': '1' },
        h('span', { class: 'w38-q__own-label' }, 'Или отдельный вариант:'), dbtn));
    }
    const form = h('div', { class: 'w38-q__form' }, formChildren);

    const metaParts = [];
    if (q.asked_at) metaParts.push('спрошен ' + timeAgo(q.asked_at));
    if (q.asks_count > 1) metaParts.push('спрашивали ' + q.asks_count + ' раз');
    const meta = metaParts.length
      ? h('div', { class: 'w38-q__meta' },
        metaParts.map((t) => h('span', { class: 'w38-q__meta-item' }, t)))
      : null;
    const linked = (q.linked.length || q.asks_count > 1)
      ? h('div', { class: 'w38-q__linked', 'data-question-linked': String(q.linked.length) },
        'Тот же вопрос, ответ будет общим'
        + (q.linked.length
          ? ': ' + q.linked.map((x) => personName(x.agent) || x.agent || x.card_id).filter(Boolean).join(', ')
          : '') + ' · спрашивали ' + q.asks_count + ' раз')
      : null;
    const blockedWarn = q.blocked_card
      ? h('div', { class: 'w38-q__blocked', 'data-question-blocked-card': q.blocked_card.id },
        icon('warning', { size: 12 }),
        h('span', null, 'Карточка всё ещё ждёт: ' + (q.blocked_card.title || q.blocked_card.id)))
      : null;
    const suggest = q.suggest_close
      ? (() => {
        const btn = h('button', {
          type: 'button', class: 'btn btn--secondary btn--sm', 'data-action': 'question-confirm-close',
          title: 'Закрыть вопрос как отвеченный вашим сообщением; вернуть можно кнопкой «Вернуть»',
        }, icon('check', { size: 12 }), 'Закрыть');
        btn.addEventListener('click', async () => {
          if (btn.disabled) return;
          btn.disabled = true;
          try {
            await post(questionActionPath(rid, q.id, 'confirm-close'), {
              message_id: q.suggest_close.message_id || '',
            }, 'Вопрос закрыт — вернуть можно кнопкой «Вернуть»');
          } finally {
            btn.disabled = false;
          }
        });
        const excerpt = q.suggest_close.excerpt ? ' «' + q.suggest_close.excerpt + '»' : '';
        return h('div', { class: 'w38-q__suggest', 'data-suggest-close': q.id },
          icon('info', { size: 13 }),
          h('span', { class: 'w38-q__suggest-text' },
            'Похоже, ответ уже дан' + excerpt + ' — закрыть?'),
          btn);
      })()
      : null;
    const clearWarn = q.clear === false
      ? h('div', { class: 'w38-q__clear', 'data-question-unclear': '1' },
        'Вопрос сформулирован неполно'
        + (q.clear_issues.length ? ': ' + q.clear_issues.join('; ') : '') + '.')
      : null;

    // Подсказка «похоже, ответ уже дан» — компактная, НАД формой; форма остаётся.
    appendClean(card, top, text, why, rec, optionsBox, suggest, form, meta, linked,
      blockedWarn, clearWarn);
    return card;
  }

  function autoClosedBlock() {
    if (!closedAuto.length) return null;
    const rows = closedAuto.map((item) => {
      const btn = h('button', {
        type: 'button', class: 'btn btn--ghost btn--sm', 'data-action': 'question-reopen',
        'data-question-id': item.id,
        title: 'Вернуть вопрос в открытые — он снова появится в списке',
      }, icon('history', { size: 12 }), 'Вернуть');
      btn.addEventListener('click', async () => {
        if (btn.disabled) return;
        btn.disabled = true;
        try {
          await post(questionActionPath(rid, item.id, 'reopen'), {}, 'Вопрос возвращён — он снова ждёт ответа');
        } finally {
          btn.disabled = false;
        }
      });
      return h('div', { class: 'w38-auto__row', 'data-auto-closed': item.id },
        h('div', { class: 'w38-auto__text' },
          h('div', null, item.text),
          h('div', { class: 'w38-auto__why' }, closedAutoLine(item) || item.reason)),
        btn);
    });
    return h('details', {
      class: 'w38-auto', 'data-auto-closed-list': String(closedAuto.length),
    },
    h('summary', { class: 'w38-auto__summary' },
      'Закрыто автоматически: ' + closedAuto.length + ' — ответ уже дан, вернуть можно одной кнопкой'),
    h('div', { class: 'w38-auto__rows' }, rows));
  }

  /** Свёрнутый подраздел «Решил руководитель (N)» с кнопкой «Изменить» (1.17.0). */
  function leaderBlock() {
    const decided = leaderDecidedOf(d);
    const queue = leaderQueueOf(d);
    if (!decided.length && !queue.count) return null;
    const rows = decided.map((item) => {
      const btn = h('button', {
        type: 'button', class: 'btn btn--ghost btn--sm', 'data-action': 'leader-undo',
        'data-leader-kind': item.kind || '', 'data-leader-id': item.id || '',
        title: 'Вернуть пункт вам — он снова появится в списке со статусом «пересмотреть»',
      }, icon('history', { size: 12 }), 'Изменить');
      btn.addEventListener('click', async () => {
        if (btn.disabled) return;
        btn.disabled = true;
        try {
          await post('/api/requests/' + enc(rid) + '/actions', leaderUndoBody(item),
            'Пункт возвращён вам — статус «пересмотреть»');
        } finally {
          btn.disabled = false;
        }
      });
      const timeText = item.time_text || (item.at ? timeAgo(item.at) : '');
      const bits = [item.kind_label, item.decision_label, item.decision_text,
        item.rule_id ? 'правило: ' + item.rule_id : '', item.level_label ? 'важность: ' + item.level_label : '',
        timeText].filter(Boolean);
      return h('div', {
        class: 'w38-leader__row',
        'data-leader-item': String(item.kind || '') + ':' + String(item.id || ''),
        'data-leader-level': item.level || '',
      },
      h('div', { class: 'w38-leader__text' },
        h('div', { class: 'w38-leader__title' }, cleanVisibleText(item.title || item.id || '')),
        h('div', { class: 'w38-leader__why', title: item.why || '' }, bits.join(' · ')),
        item.why ? h('div', { class: 'w38-leader__why', 'data-leader-why': '1' }, 'Почему: ' + item.why) : null),
      btn);
    });
    const queueNode = queue.count
      ? h('div', { class: 'w38-leader__queue', 'data-leader-queue': String(queue.count) },
        'Решает руководитель (ожидает решения): ' + queue.count
        + (queue.card_id ? ' · карточка ' + cleanVisibleText(queue.card_id) : '')
        + (queue.items.length
          ? ' — ' + queue.items.map((x) => cleanVisibleText(x.title)).filter(Boolean).join('; ')
          : ''))
      : null;
    const summary = 'Решил руководитель (' + decided.length + ')'
      + (queue.count ? ' · ждёт руководителя: ' + queue.count : '');
    return h('details', {
      class: 'w38-leader', 'data-leader-list': String(decided.length),
      'data-leader-count': String(decided.length),
    },
    h('summary', { class: 'w38-auto__summary' }, summary),
    h('div', { class: 'w38-leader__rows' }, rows),
    queueNode);
  }

  /** Свёрнутая строка «Принято, передано руководителю (N)» с временем и «Вернуть». */
  function acceptedBlock() {
    if (!accepted.length) return null;
    const rows = accepted.map((item) => {
      const btn = h('button', {
        type: 'button', class: 'btn btn--ghost btn--sm', 'data-action': 'consent-undo',
        'data-consent-kind': item.kind || '', 'data-consent-id': item.id || '',
        title: 'Вернуть пункт — он снова появится в списке и в счётчике',
      }, icon('history', { size: 12 }), 'Вернуть');
      btn.addEventListener('click', async () => {
        if (btn.disabled) return;
        btn.disabled = true;
        try {
          await post('/api/requests/' + enc(rid) + '/actions', consentUndoBody(item),
            'Пункт возвращён — снова ждёт вашего решения');
        } finally {
          btn.disabled = false;
        }
      });
      const timeText = item.time_text || (item.at ? timeAgo(item.at) : '');
      return h('div', { class: 'w38-accepted__row', 'data-consent': String(item.kind || '') + ':' + String(item.id || ''),
        'data-consent-auto': item.auto ? '1' : '0' },
      h('div', { class: 'w38-accepted__text' },
        h('div', { class: 'w38-accepted__title' }, item.title || item.id || ''),
        h('div', { class: 'w38-accepted__why' }, [item.label, timeText].filter(Boolean).join(' · '))),
      btn);
    });
    return h('details', {
      class: 'w38-accepted', 'data-accepted-list': String(accepted.length),
    },
    h('summary', { class: 'w38-auto__summary' }, acceptedConsentLine(accepted.length)),
    h('div', { class: 'w38-accepted__rows' }, rows));
  }

  function waitingItemNode(item) {
    if (item.kind === 'question') return questionCard(item.question);
    if (item.kind === 'blocked') return blockedCard(item);
    if (item.kind === 'decision') return decisionCard(item);
    if (item.kind === 'step') return stepCard(item);
    if (item.kind === 'approval') return approvalCard(item);
    return needsCard(item);       // limit / action (вне системы)
  }

  const content = [];
  let onePanel = null;
  let oneOpenedAt = 0;
  let listHost = null;
  let flatItems = [];
  const clickIn = (node, selector) => {
    try {
      const btn = node && typeof node.querySelector === 'function' ? node.querySelector(selector) : null;
      if (btn && typeof btn.click === 'function' && !btn.disabled) { btn.click(); return true; }
    } catch { /* мини-DOM */ }
    return false;
  };
  const openOne = (idx) => {
    if (!listHost || idx < 0 || idx >= flatItems.length) return;
    if (onePanel && onePanel.parentNode) onePanel.parentNode.removeChild(onePanel);
    onePanel = null;
    flatItems.forEach((row) => { if (row.node) row.node.hidden = true; });
    const entry = flatItems[idx];
    const item = entry.item;
    noteExpand(item);
    oneOpenedAt = Date.now();
    const cardNode = waitingItemNode(item);
    onePanel = buildOneItemPanel(item, {
      index: idx, total: flatItems.length,
      cardNode,
      onBack: () => {
        if (onePanel && onePanel.parentNode) onePanel.parentNode.removeChild(onePanel);
        onePanel = null;
        flatItems.forEach((row) => { if (row.node) row.node.hidden = false; });
      },
      onPrev: () => openOne(idx - 1),
      onNext: () => openOne(idx + 1),
      onAgree: (option) => {
        const elapsed = Date.now() - oneOpenedAt;
        noteConsent(item, elapsed);
        let clicked = false;
        if (option && option.id) clicked = clickIn(cardNode, '[data-option-id="' + String(option.id) + '"], [data-proposed-id="' + String(option.id) + '"]');
        if (!clicked) {
          clicked = clickIn(cardNode, '[data-action="answer-proposed"][data-recommended="1"]')
            || clickIn(cardNode, '[data-action="wait-step-agree"], [data-action="wait-decision-accept"], [data-action="wait-approval-once"]')
            || clickIn(cardNode, '[data-action="answer-question"]');
        }
        if (!clicked) toast('У этого пункта нет действия «Согласен» — откройте его в списке', 'info');
      },
      onDisagree: () => {
        const clicked = clickIn(cardNode, '[data-action="wait-decision-reject"], [data-action="wait-step-dismiss"], [data-action="wait-approval-deny"], [data-action="wait-approval-dismiss"], [data-action="question-stale"]');
        if (!clicked) toast('У этого пункта нет действия «Не согласен» — можно написать комментарий', 'info');
      },
      onComment: () => {
        try {
          const ta = cardNode && typeof cardNode.querySelector === 'function' ? cardNode.querySelector('textarea') : null;
          if (ta && typeof ta.focus === 'function') ta.focus();
        } catch { /* ignore */ }
      },
      onDictate: () => {
        try {
          const ta = cardNode && typeof cardNode.querySelector === 'function' ? cardNode.querySelector('textarea') : null;
          if (ta && typeof ta.focus === 'function') ta.focus();
          toast('Надиктуйте ответ в поле комментария — текст можно поправить перед отправкой', 'info');
        } catch { /* ignore */ }
      },
    });
    if (listHost.appendChild) listHost.appendChild(onePanel);
    try { if (onePanel.scrollIntoView) onePanel.scrollIntoView({ block: 'nearest' }); } catch { /* ignore */ }
  };
  const renderItem = (item, idx) => {
    const node = waitingItemNode(item);
    if (!node) return null;
    flatItems.push({ item, node });
    const btn = detailButton(item, () => openOne(idx));
    if (btn) {
      const more = h('div', { class: 'w38-item-more', 'data-item-more': '1' }, btn);
      try { node.appendChild(more); } catch { /* мини-DOM */ }
    }
    return node;
  };
  if (waitItems.length) {
    const list = h('div', { class: 'w38-wait-list', 'data-wait-list': String(waitItems.length) });
    listHost = list;
    const section = (key, title, items) => {
      const nodes = items.map((item, idx) => renderItem(item, flatItems.length)).filter((n) => n && typeof n.nodeType === 'number');
      return h('section', {
        class: 'w38-sub w38-sub--wait', 'data-wait-section': key,
        'data-wait-section-count': String(nodes.length),
      }, h('h3', { class: 'w38-sub__title' }, title + ' (' + nodes.length + ')'),
      h('div', { class: 'w38-sub__items' }, nodes));
    };
    if (groups.respond.length) list.appendChild(section('respond', 'Нужен ваш ответ', groups.respond));
    if (groups.approve.length) list.appendChild(section('approve', 'Согласовать', groups.approve));
    content.push(list);
  }
  const leaderBox = leaderBlock();
  if (leaderBox) content.push(leaderBox);
  const acceptedBox = acceptedBlock();
  if (acceptedBox) content.push(acceptedBox);
  const autoBox = autoClosedBlock();
  if (autoBox) content.push(autoBox);

  if (!waitItems.length) {
    content.push(h('div', { class: 'w38-proj__empty' },
      closedAuto.length || accepted.length
        ? 'Открытых пунктов нет — принятые и закрытые автоматически можно вернуть выше.'
        : ''));
  }
  // Волна 38 (Д111): блок «Вопросы и одобрения» тоже сворачивается общим компонентом
  // (единый заголовок со стрелкой, память по задаче, «Свернуть всё»).
  const heading = totalWaiting > 0 ? 'Вопросы и одобрения: ' + totalWaiting : 'Вопросы и одобрения';
  const sec = createSection({
    key: 'w38-top', requestId: rid, id: 'questions',
    title: heading,
    hint: 'Нужен ваш ответ: вопросы, блокировки карточек, лимиты. Согласовать: шаги, решения, разрешения.',
    card: true, className: 'w38-top', defaultOpen: true,
    summary: [],
    attrs: { id: 'questions', 'data-questions': '1',
             'data-questions-open': String(openQs.length),
             'data-wait-total': String(totalWaiting),
             'data-wait-items': String(waitItems.length),
             'data-accepted-count': String(accepted.length),
             'data-leader-count': String(leaderDecidedOf(d).length),
             'aria-label': 'Вопросы и одобрения' },
    content: () => content,
  });
  return sec.element;
}

export default { buildQuestionsBlock, questionActionPath, answerBodyForQuestion, needDoneBody,
  cardAnswerPosts, revealWaitingBlock, normalizeQuestion, proposedAnswerBody, consentUndoBody,
  importanceBadge, leaderUndoBody };
