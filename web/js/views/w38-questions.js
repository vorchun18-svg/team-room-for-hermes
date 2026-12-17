/**
 * w38-questions.js — блок «Нужен ваш ответ» в ОСНОВНОМ поле задачи (Д101,
 * Д110, Д103, Д104, Д119).
 *
 * Почему отдельный файл: раньше вопросы жили в правой колонке и наплывали на
 * соседние блоки. Теперь это первый крупный блок основного поля:
 *   * вопрос — крупным шрифтом, сразу с пояснением «зачем», вариантами и
 *     рекомендацией; отвечать можно, не открывая свод;
 *   * автозакрытые вопросы — отдельной свёрнутой строкой с кнопкой «Вернуть»
 *     (`POST /api/requests/<rid>/questions/<qid>/reopen`);
 *   * «похоже, ответ уже дан — закрыть?» — одна строка с кнопкой
 *     (`POST …/questions/<qid>/confirm-close`);
 *   * плашки лимитов («<Профиль> остановлен: кончился лимит провайдера …»)
 *     с кнопкой «Сменить модель» и действия владельцу с кнопкой «Сделано».
 *
 * Контракты K3/K5. Модуль чистый в части адресов и тел (`questionActionPath`,
 * `answerBodyForQuestion`, `needDoneBody`) — проверяется node-тестами.
 */

import { h, timeAgo } from '../util.js';
import { icon } from '../icons.js';
import { ensureCss } from '../ui.js';
import { createSection } from './section-collapse.js';
import {
  questionsModel, needsItemsOf, waitingCountAll, limitExplain, closedAutoLine,
  normalizeQuestion,
} from './w38-model.js';
import { personName } from './request-util.js';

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

/** Тело кнопки «Сделано» у пункта-действия K5 (снимает блокировку карточки). */
export function needDoneBody(item) {
  const it = item && typeof item === 'object' ? item : {};
  const cardId = String(it.card_id || '').trim();
  if (cardId) {
    return { action: 'unblock', task_id: cardId, item_id: String(it.id || ''), need_kind: String(it.kind || 'action') };
  }
  return null; // без карточки «Сделано» нечего снимать — кнопку не рисуем (нет мёртвой кнопки)
}

function optionsOf(q) {
  return Array.isArray(q.options) ? q.options : [];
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
  const needs = needsItemsOf(d);
  const totalWaiting = waitingCountAll(d);
  const openQs = model.open.filter((q) => q.id && q.text);
  const closedAuto = model.closedAuto;
  if (!openQs.length && !needs.length && !closedAuto.length) return null;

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

  function needsCard(item) {
    const isLimit = item.kind === 'limit';
    const box = h('div', {
      class: ['w38-need', isLimit ? 'w38-need--limit' : 'w38-need--action'],
      'data-need-kind': item.kind, 'data-need-id': item.id || '',
      'data-card-id': item.card_id || '',
    });
    const title = isLimit
      ? (item.title || (item.profile ? item.profile + ' остановлен: кончился лимит провайдера ' + (item.provider || '') : 'Участник остановлен: кончился лимит'))
      : (item.title || 'Нужно ваше действие');
    box.appendChild(h('div', { class: 'w38-need__title' }, title));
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

  function questionCard(q) {
    const card = h('article', {
      class: ['w38-q', q.blocking ? 'w38-q--blocking' : ''],
      'data-question-id': q.id, 'data-question': q.id,
      'data-blocking': q.blocking ? '1' : '0',
    });
    const top = h('div', { class: 'w38-q__top' },
      q.blocking
        ? h('span', { class: 'chip chip--warn', title: 'Без ответа на этот вопрос работа стоит' }, 'Блокирует работу')
        : h('span', { class: 'chip chip--muted' }, 'Можно ответить позже'),
      q.from ? h('span', { class: 'chip chip--outline', title: 'Кто спрашивает' }, personName(q.from) || q.from) : null,
      q.source ? h('span', { class: 'chip chip--muted', title: 'Откуда вопрос' },
        q.source === 'card' ? 'из карточки' : (q.source === 'candidate' ? 'из сообщения руководителя' : String(q.source))) : null);
    const text = h('p', { class: 'w38-q__text' }, q.text);
    const why = q.why
      ? h('div', { class: 'w38-q__why', 'data-question-why': '1' }, 'Зачем это нужно: ' + q.why)
      : null;
    const rec = q.recommendation
      ? h('div', { class: 'w38-q__rec', 'data-question-rec': '1' },
        icon('lightbulb', { size: 13 }), h('span', null, 'Рекомендация: ' + q.recommendation))
      : null;
    const options = optionsOf(q);
    let optionsBox = null;
    if (options.length) {
      optionsBox = h('div', { class: 'w38-q__options', role: 'group', 'aria-label': 'Варианты ответа' });
      for (const option of options) {
        const btn = h('button', {
          type: 'button', class: 'btn btn--secondary btn--sm w38-q__option',
          'data-action': 'answer-option', 'data-option-id': option.id,
          title: option.recommended ? 'Рекомендуемый вариант' : 'Ответить этим вариантом',
        }, h('span', { class: 'w38-q__option-label' }, option.label),
        option.recommended ? h('span', { class: 'w38-q__option-rec' }, 'рекомендуем') : null);
        btn.addEventListener('click', () => answerOption(q, option, btn));
        optionsBox.appendChild(btn);
      }
    }
    const key = 'w38q:' + rid + ':' + String(q.id || '');
    const ta = h('textarea', {
      class: 'textarea w38-q__input', rows: '2', maxlength: '4000',
      'aria-label': 'Ваш ответ на вопрос: ' + q.text,
      placeholder: options.length ? 'Или свой ответ…' : 'Ваш ответ — надиктуйте или напишите',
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
    const form = h('div', { class: 'w38-q__form' }, ta, h('div', { class: 'w38-q__actions' }, send));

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

    card.append(top, text, why, rec, optionsBox, form, meta, linked, suggest, clearWarn);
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

  const content = [];
  if (needs.length) {
    const needsBox = h('div', { class: 'w38-needs', 'data-needs-items': String(needs.length) });
    for (const item of needs) needsBox.appendChild(needsCard(item));
    content.push(needsBox);
  }

  const qBox = h('div', { class: 'w38-questions' });
  if (openQs.length) {
    const list = h('div', { class: 'w38-questions__list', 'data-question-list': 'main' },
      openQs.map(questionCard));
    qBox.appendChild(list);
  }
  const autoBox = autoClosedBlock();
  if (autoBox) qBox.appendChild(autoBox);
  if (qBox.childNodes.length) content.push(qBox);

  if (!openQs.length && !needs.length) {
    content.push(h('div', { class: 'w38-proj__empty' },
      closedAuto.length ? 'Открытых вопросов нет — закрытые автоматически можно вернуть выше.' : ''));
  }
  // Волна 38 (Д111): блок «Нужен ваш ответ» тоже сворачивается общим
  // компонентом (единый заголовок со стрелкой, память по задаче, «Свернуть всё»).
  const sec = createSection({
    key: 'w38-top', requestId: rid, id: 'questions',
    title: 'Нужен ваш ответ',
    hint: 'Вопросы, действия и лимиты, которые ждут вашего участия',
    card: true, className: 'w38-top', defaultOpen: true,
    summary: totalWaiting > 0 ? [{ text: 'Ждёт вас: ' + totalWaiting, tone: 'warn' }] : [],
    attrs: { id: 'questions', 'data-questions': '1',
             'data-questions-open': String(openQs.length),
             'aria-label': 'Нужен ваш ответ' },
    content: () => content,
  });
  return sec.element;
}

export default { buildQuestionsBlock, questionActionPath, answerBodyForQuestion, needDoneBody,
  normalizeQuestion };
