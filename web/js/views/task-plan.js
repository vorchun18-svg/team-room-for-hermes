/**
 * task-plan.js — блок «План» страницы задачи (волна 32, пакет C1; Д36, Д45, Д43, Д40).
 *
 * Что видит человек (Требования §«Работа в задачах», эталон Vault):
 *   * сворачиваемый блок «План» — тот же общий компонент, что «Свод», «Файлы»,
 *     «Дерево работ» (`section-collapse.js`): одна стрелка, запоминание выбора,
 *     краткая суть в заголовке («согласовано 3 из 5»);
 *   * пункты плана с кнопками «Согласен», «Не согласен» (+ вариант текстом или
 *     диктовкой — общий компонент `dictation-auto`), «Нужен материал» (общий
 *     механизм вложений `attach-picker.js`), «Обсудить»;
 *   * итог «согласовано N из M» и кнопка «Согласовать план» — при спорных
 *     пунктах сначала подтверждение (что именно спорно и что будет дальше);
 *   * после согласования — «Утверждённый пакет» (ссылки на файлы) и
 *     «Передать в комнату…»;
 *   * ветки работы — карточки «Да / Нет / Свой вариант» теми же классами, что
 *     «Предложение руководителя» (`view-proposal.css`, подписи — `branchMeta`).
 *
 * Сети модуль не знает: `api.post`/`api.get` приходят из `ctx`, поэтому тесты
 * подставляют свой клиент, а страница — настоящий.
 *
 * Действия (контракт B1, через `POST /api/requests/<rid>/actions`):
 *   plan_item {item_id, response: agree|disagree|material|discuss, text?, attachments?}
 *   plan_approve {allow_disputed?: bool} · plan_reopen
 *   branch_decide {branch_id, decision: yes|no|custom, text?}
 * Пакет (контракт B2): GET `/api/requests/<rid>/package`, действия
 * `package_build`, `package_handover {room_id}`.
 */

import { h, timeAgo, shortId } from '../util.js';
import { icon } from '../icons.js';
import { ensureCss, confirmDialog } from '../ui.js';
import { createSection } from './section-collapse.js';
import { createAttachPicker } from '../attach-picker.js';
import { branchMeta, taskHref } from './proposal-card.js';
import { planModel, planSummaryChips, packageModel, specModel, specSummaryChips } from './task-plan-model.js';
import { buildSpecPanel, SPEC_HINTS } from './task-spec.js';   // W33-C1: единый блок «ТЗ и план» (K1)

/** Стили блока — отдельным файлом (ensureCss дедуплицирует по href). */
export const PLAN_CSS = 'css/task-plan.css';
/** Стили карточек веток и кнопок «как у предложения» — переиспользуем. */
const PROPOSAL_CSS = 'css/view-proposal.css';

/** Подсказки кнопок: что будет после нажатия (правило «без тупиков»). */
export const PLAN_HINTS = {
  agree: 'Пункт согласован. Руководитель увидит ваш ответ; работа не начнётся до согласования плана.',
  disagree: 'Скажите, что не так — текстом или диктовкой. Пункт станет спорным, план согласовать нельзя, пока спор не снят.',
  material: 'Приложите файл или напишите, какой материал нужен. Пункт попадёт в работу только с материалом.',
  discuss: 'Вопрос к пункту — руководитель ответит в обсуждении пункта.',
  approve: 'План уходит в работу: шаги станут заданиями команды. Согласовать можно и с расхождениями — их будет видно.',
  approveDisputed: 'В плане есть спорные пункты. Согласование пройдёт, только если вы это подтвердите.',
  reopen: 'Вернуть план в обсуждение: работа по нему приостанавливается, пункты снова можно менять.',
  build: 'Собрать файлы пакета: утверждённый план и журнал обсуждения.',
  handover: 'Передать пакет в другую комнату — там появится задача со ссылкой на пакет. Работа не запускается.',
};

/* ─────────────────────────────────────────────────────────────── помощники */

function txt(value, limit) {
  const s = String(value === null || value === undefined ? '' : value).trim();
  if (!s) return '';
  return limit && s.length > limit ? s.slice(0, limit) + '…' : s;
}

/** Прошедшее время или пусто — для строк обсуждения. */
function when(ts) {
  const n = Number(ts) || 0;
  return n ? timeAgo(n) : '';
}

/* ─────────────────────────────────────────────────────────────────── вид */

/**
 * Собрать блок «План» (сворачиваемый).
 *
 * @param {object} opts
 * @param {object} opts.detail ответ `GET /api/requests/<id>` (поле `plan`)
 * @param {string} opts.roomId комната (ссылки на задачи)
 * @param {string} opts.requestId id задачи (адрес API)
 * @param {object} [opts.api] `ctx.api`
 * @param {Function} [opts.toast]
 * @param {Function} [opts.refresh] перечитать страницу
 * @param {Function} [opts.confirm] подтверждение (по умолчанию `confirmDialog`)
 * @param {Array<{id:string,title:string}>} [opts.rooms] комнаты для «Передать в комнату…»
 * @returns {HTMLElement|null} `null`, если плана нет (состояние `none`)
 */
export function buildTaskPlan(opts = {}) {
  const o = opts || {};
  const detail = o.detail && typeof o.detail === 'object' ? o.detail : {};
  const model = planModel(detail.plan);
  // W33-C1 (K1): «ТЗ и план» — одна сущность. Сводка ТЗ приходит в детали
  // (`spec: {state, version, passed, total}`), полное ТЗ читает панель.
  const spec = specModel(detail.spec);
  // Нет ни плана, ни ТЗ — блока нет: старая задача выглядит как раньше.
  if (!model.present && !spec.present) return null;

  const api = o.api || null;
  const toast = typeof o.toast === 'function' ? o.toast : () => {};
  const refresh = typeof o.refresh === 'function' ? o.refresh : null;
  const ask = typeof o.confirm === 'function' ? o.confirm : confirmDialog;
  const roomId = txt(o.roomId, 64);
  const requestId = txt(o.requestId, 40);

  ensureCss(PLAN_CSS);
  ensureCss(PROPOSAL_CSS);

  const base = '/api/requests/' + encodeURIComponent(requestId);

  // W33-C1: панель ТЗ сверху и поле «Обсудить» снизу. `null`, если ТЗ нет.
  const specPanel = spec.present
    ? buildSpecPanel({ detail, requestId, api, toast, refresh })
    : null;
  const hasSpec = !!specPanel;

  /**
   * Один путь отправки действия: `busy` на кнопке — чтобы второе нажатие не
   * отправило ответ дважды, а текст ошибки сервера был человеческим.
   */
  async function send(action, body, btn, okText) {
    if (!api || typeof api.post !== 'function') {
      toast('Нет связи с приложением — действие не отправлено', 'danger');
      return null;
    }
    if (btn && btn.disabled) return null;
    if (btn) btn.disabled = true;
    try {
      const res = await api.post(base + '/actions', Object.assign({ action }, body || {}));
      toast(okText, 'ok');
      if (refresh) await refresh({ force: true });
      return res || {};
    } catch (err) {
      toast((err && err.message) || 'Не удалось отправить — попробуйте ещё раз', 'danger');
      if (btn) btn.disabled = false;
      return null;
    }
  }

  /* ── тело блока (без заголовка: он у общего компонента) ─────────────── */

  const body = h('div', { class: 'task-plan' + (model.known ? '' : ' task-plan--unknown')
    + (hasSpec ? ' task-plan--with-spec' : '') });

  // K1: сверху — ТЗ (цель, результаты, пункты-критерии, сверка, история версий).
  if (specPanel) body.appendChild(specPanel.top);

  if (model.present) {
    if (hasSpec) body.appendChild(h('div', { class: 'task-plan__subcap' }, 'План работы'));
    body.appendChild(h('p', { class: 'task-plan__lead' }, introText(model)));

    if (model.items.length) {
      body.appendChild(h('ol', { class: 'task-plan__items', 'data-plan-items': String(model.items.length) },
        model.items.map((item) => itemRow(item))));
    } else {
      body.appendChild(h('div', { class: 'task-plan__empty small muted' },
        'В плане пока нет пунктов — руководитель пришлёт их после изучения задачи.'));
    }

    if (model.branches.length) body.appendChild(branchesBlock(model));

    if (model.approved) body.appendChild(packageBlock());
  } else if (hasSpec) {
    // ТЗ есть, плана ещё нет — это не ошибка: план приходит вместе с ТЗ или
    // после замечания. Решение человека (согласование) доступно и без пунктов.
    body.appendChild(h('div', { class: 'task-plan__empty small muted' },
      'План работы руководитель пришлёт вместе с ТЗ — после вашего замечания или сразу после согласования.'));
  }

  const foot = footer(model);
  if (foot && foot.childNodes && foot.childNodes.length) body.appendChild(foot);

  // K1: внизу — «Обсудить ТЗ и план» (поле + диктовка + вложения).
  if (specPanel) body.appendChild(specPanel.bottom);

  const section = createSection({
    key: 'plan',
    requestId,
    // K1/Д66: одно место — «ТЗ и план (версия N)»: руководитель составляет ТЗ,
    // план — его рабочая часть; согласование одно.
    title: hasSpec
      ? 'ТЗ и план' + (spec.version ? ' (версия ' + spec.version + ')' : '')
      : 'План',
    hint: hasSpec
      ? 'Цель, результаты и пункты-критерии готовности; до вашего согласования исполнители не начинаются'
      : 'Предложение руководителя: шаги, вопросы и ветки работы. Пока план не согласован, работа не начинается',
    // Открыт, когда человеку есть что решать (утвердить ТЗ и план) и когда они
    // уже согласованы или переданы: итог не прячем за стрелку.
    defaultOpen: hasSpec
      ? (spec.canApprove || spec.isApproved)
      : (model.canApprove || model.state === 'approved' || model.state === 'handed_over'),
    summary: hasSpec ? specSummaryChips(detail.spec) : planSummaryChips(detail.plan),
    className: 'task-plan-sec',
    content: () => [body],
  });
  // P1: итог и «Согласовать» — ВНЕ сворачиваемого тела. Свёрнутый блок раньше
  // прятал единственную кнопку решения; теперь она всегда под заголовком.
  const pin = h('div', { class: 'task-plan__pin' });
  if (hasSpec) {
    // Неизвестное состояние — без счётчиков (правило волны 32): только заголовок
    // с версией, без чисел и без кнопок решения.
    if (spec.known) pin.appendChild(specTotals(spec));
    if (model.present) pin.appendChild(totalsRow(model, true));
    if (spec.canApprove) pin.appendChild(specApproveButton());
  } else {
    pin.appendChild(totalsRow(model, true));
    if (model.canApprove) pin.appendChild(approveButton(model));
  }
  section.element.insertBefore(pin, section.body);
  return section.element;

  /* ── пункт плана ────────────────────────────────────────────────────── */

  function itemRow(item) {
    const row = h('li', {
      class: 'task-plan__item task-plan__item--' + item.status,
      'data-plan-item': item.id,
      'data-item-status': item.status,
    });
    row.appendChild(h('div', { class: 'task-plan__item-head' },
      h('span', { class: 'chip chip--muted task-plan__kind', title: 'Вид пункта: ' + item.kindLabel },
        item.kindLabel),
      h('div', { class: 'task-plan__text' }, item.text),
      h('span', {
        class: 'chip chip--' + item.statusTone + ' task-plan__status',
        'data-plan-status': item.status,
        title: 'Состояние пункта: ' + item.statusLabel,
      }, item.statusLabel)));
    if (item.needsMaterial) {
      row.appendChild(h('div', { class: 'task-plan__material small' },
        icon('attach', { size: 11 }),
        h('span', null, 'Нужен материал — приложите файл или уточните, что нужно.')));
    }
    if (item.thread.length) {
      row.appendChild(h('ol', { class: 'task-plan__thread', 'data-plan-thread': String(item.thread.length) },
        item.thread.slice(-4).map((entry) => h('li', { class: 'task-plan__entry', 'data-entry': entry.kind },
          h('span', { class: 'task-plan__entry-by' }, entry.by || 'вы'),
          h('span', { class: 'task-plan__entry-kind' }, ' — ' + entry.kindLabel),
          entry.text ? h('span', { class: 'task-plan__entry-text' }, ': ' + entry.text) : null,
          entry.attachments.length
            ? h('span', { class: 'task-plan__entry-files small muted' },
              ' · файлов: ' + entry.attachments.length) : null,
          entry.at ? h('span', { class: 'task-plan__entry-at small muted' }, ' · ' + when(entry.at)) : null))));
    }
    if (item.canRespond) row.appendChild(itemActions(item));
    return row;
  }

  /** Четыре кнопки ответа; «Не согласен», «Нужен материал», «Обсудить» — с полем. */
  function itemActions(item) {
    const acts = h('div', {
      class: 'task-plan__actions', role: 'group', 'aria-label': 'Ответ по пункту: ' + txt(item.text, 60),
    });
    const agree = h('button', {
      type: 'button', class: 'btn btn--secondary btn--sm task-plan__act',
      'data-action': 'plan-item-agree', 'data-item-id': item.id,
      'aria-pressed': item.status === 'agreed' ? 'true' : 'false',
      title: PLAN_HINTS.agree,
    }, icon('check', { size: 11 }), 'Согласен');
    agree.addEventListener('click', () => send('plan_item', { item_id: item.id, response: 'agree' },
      agree, 'Пункт согласован: «' + txt(item.text, 60) + '»'));
    const disagree = answerForm({
      item,
      label: 'Не согласен',
      action: 'plan-item-disagree',
      response: 'disagree',
      placeholder: 'Что не так: текстом или диктовкой…',
      hint: PLAN_HINTS.disagree,
      sendLabel: 'Отправить',
      okText: 'Ответ отправлен — пункт стал спорным, руководитель увидит его',
      needText: true,
    });
    const material = answerForm({
      item,
      label: 'Нужен материал',
      action: 'plan-item-material',
      response: 'material',
      placeholder: 'Какой материал нужен: текстом или диктовкой…',
      hint: PLAN_HINTS.material,
      sendLabel: 'Отправить',
      okText: 'Просьба о материале отправлена — приложенные файлы ушли руководителю',
      needText: false,
      withAttach: true,
    });
    const discuss = answerForm({
      item,
      label: 'Обсудить',
      action: 'plan-item-discuss',
      response: 'discuss',
      placeholder: 'Вопрос к пункту: текстом или диктовкой…',
      hint: PLAN_HINTS.discuss,
      sendLabel: 'Спросить',
      okText: 'Вопрос отправлен — ответ появится в обсуждении пункта',
      needText: true,
    });
    acts.appendChild(agree);
    acts.appendChild(disagree);
    acts.appendChild(material);
    acts.appendChild(discuss);
    return acts;
  }

  /**
   * Кнопка + раскрывающееся поле ответа (одна сборка на все три ответа).
   * Поле обычное (`textarea`): микрофон ставит общий `dictation-auto`, своих
   * кнопок диктовки здесь нет (правило §9 DESIGN-NOTES).
   */
  function answerForm(cfg) {
    const wrap = h('div', { class: 'task-plan__answer' });
    const openBtn = h('button', {
      type: 'button', class: 'btn btn--ghost btn--sm task-plan__answer-open',
      'data-action': cfg.action, 'data-item-id': cfg.item.id, 'aria-expanded': 'false',
      title: cfg.hint,
    }, icon(cfg.response === 'material' ? 'attach' : cfg.response === 'discuss' ? 'comment-discussion' : 'thumbsdown',
      { size: 11 }), cfg.label);
    const ta = h('textarea', {
      class: 'textarea task-plan__input', rows: 2, placeholder: cfg.placeholder,
      'aria-label': cfg.label + ' — пояснение к пункту плана',
    });
    const picker = cfg.withAttach
      ? createAttachPicker({ api, toast, prefix: 'plan-attach', title: 'Материал к пункту плана',
        label: 'Приложить', buttonClass: 'btn btn--ghost btn--sm', rowOnAdd: false })
      : null;
    const sendBtn = h('button', {
      type: 'button', class: 'btn btn--primary btn--sm task-plan__send',
      'data-action': cfg.action + '-send', 'data-item-id': cfg.item.id,
      title: cfg.hint,
    }, icon('send', { size: 11 }), cfg.sendLabel);
    const errLine = h('div', { class: 'task-plan__err small hidden', role: 'alert' });

    const submit = () => {
      const text = String(ta.value || '').trim();
      const files = picker ? picker.goodPaths() : [];
      if (cfg.needText && !text) {
        if (typeof ta.focus === 'function') ta.focus();
        toast('Напишите пояснение — пустое поле отправить нельзя', 'warn');
        return;
      }
      if (!cfg.needText && !text && !files.length) {
        if (typeof ta.focus === 'function') ta.focus();
        toast('Прикрепите файл или напишите, какой материал нужен', 'warn');
        return;
      }
      const payload = { item_id: cfg.item.id, response: cfg.response };
      if (text) payload.text = text;
      if (files.length) payload.attachments = files;
      send('plan_item', payload, sendBtn, cfg.okText);
    };
    sendBtn.addEventListener('click', submit);
    ta.addEventListener('keydown', (ev) => {
      if (ev && ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) { ev.preventDefault(); submit(); }
    });
    openBtn.addEventListener('click', () => {
      const opening = form.hasAttribute('hidden');
      if (opening) form.removeAttribute('hidden');
      else form.setAttribute('hidden', '');
      openBtn.setAttribute('aria-expanded', opening ? 'true' : 'false');
      if (opening) { try { ta.focus({ preventScroll: true }); } catch { /* старый браузер */ } }
    });
    const form = h('div', { class: 'task-plan__form', hidden: true },
      h('div', { class: 'task-plan__form-row' }, ta),
      picker ? h('div', { class: 'task-plan__form-row task-plan__form-row--files' },
        picker.button, picker.chipsHost, picker.row) : null,
      h('div', { class: 'task-plan__form-row task-plan__form-row--send' }, sendBtn),
      errLine);
    wrap.appendChild(openBtn);
    wrap.appendChild(form);
    return wrap;
  }

  /* ── итог и согласование ────────────────────────────────────────────── */

  function totalsRow(m, compact) {
    const row = h('div', { class: 'task-plan__totals', 'data-plan-totals': String(m.agreed) + '/' + String(m.total) });
    if (m.known) {
      // В несворачиваемой строке итог уже стоит чипом в заголовке — не дублируем.
      if (!compact) row.appendChild(h('span', { class: 'task-plan__total-text' },
        'согласовано ' + m.agreed + ' из ' + m.total));
      if (m.disputed) row.appendChild(h('span', { class: 'chip chip--warn task-plan__total-chip' },
        'спорных: ' + m.disputed));
      if (m.needsMaterial) row.appendChild(h('span', { class: 'chip chip--info task-plan__total-chip' },
        'нужен материал: ' + m.needsMaterial));
      if (m.state === 'approved' || m.state === 'handed_over') {
        row.appendChild(h('span', { class: 'chip chip--ok task-plan__total-chip' }, 'план согласован'));
      }
    }
    // Неизвестное состояние — без счётчиков, но с честной причиной (не тупик):
    // человек видит, что делать нечего, и понимает, почему.
    return row;
  }

  function introText(m) {
    if (!m.known) {
      return 'План в состоянии, которое эта версия приложения не знает: кнопок нет. Обновите страницу позже — '
        + 'состояние покажет сервер.';
    }
    if (m.state === 'approved') {
      return 'План согласован — по нему можно собрать пакет и передать в другую комнату.';
    }
    if (m.state === 'handed_over') {
      return 'План передан в работу другой комнаты. Изменения здесь уже не применяются.';
    }
    if (m.state === 'discussing') {
      return 'План обсуждается: правьте пункты ответами ниже. Работа не начнётся, пока план не согласован.';
    }
    return 'Это предложение руководителя: перед началом работы проверьте шаги. '
      + 'Исполнители не запускаются до согласования плана.';
  }

  /** Кнопка «Согласовать план» — одна на блок (живёт в несворачиваемой части). */
  function approveButton(m) {
    const approve = h('button', {
      type: 'button', class: 'btn btn--primary btn--sm task-plan__approve',
      'data-action': 'plan-approve',
      title: m.needsDisputedOk ? PLAN_HINTS.approveDisputed : PLAN_HINTS.approve,
    }, icon('check-all', { size: 12 }), 'Согласовать план');
    approve.addEventListener('click', () => approvePlan(m, approve));
    return approve;
  }

  function footer(m) {
    const foot = h('div', { class: 'task-plan__footer', role: 'group', 'aria-label': 'Согласование ТЗ и плана' });
    // K1: у согласованных ТЗ и плана возврат один — `spec_reopen` (то же, что
    // `plan_reopen`); двух кнопок «вернуть» не показываем.
    const canReopen = hasSpec ? spec.canReopen : m.canReopen;
    if (canReopen) {
      const reopen = h('button', {
        type: 'button', class: 'btn btn--secondary btn--sm task-plan__reopen',
        'data-action': hasSpec ? 'spec-reopen' : 'plan-reopen',
        title: hasSpec ? SPEC_HINTS.reopen : PLAN_HINTS.reopen,
      }, icon('history', { size: 12 }), 'Вернуть в доработку');
      reopen.addEventListener('click', () => send(hasSpec ? 'spec_reopen' : 'plan_reopen', {}, reopen,
        hasSpec ? 'ТЗ и план снова обсуждаются — правки и замечания открыты'
          : 'План снова обсуждается — пункты можно менять'));
      foot.appendChild(reopen);
    }
    if (!hasSpec && !m.canApprove && !m.canReopen && m.known && m.items.length === 0) {
      foot.appendChild(h('span', { class: 'small muted' }, 'Согласовывать пока нечего.'));
    }
    return foot;
  }

  /* ── ТЗ и план: итог в заголовке и одно согласование (K1) ───────────── */

  /** Строка под заголовком: версия, состояние, счёт пунктов и сверки. */
  function specTotals(m) {
    const row = h('div', {
      class: 'task-spec__totals',
      'data-spec-totals': String(m.passed) + '/' + String(m.total),
    });
    row.appendChild(h('span', { class: 'task-spec__totals-ver' },
      'ТЗ и план' + (m.version ? ' · версия ' + m.version : '')));
    if (m.known) {
      row.appendChild(h('span', { class: 'chip chip--' + m.stateTone }, m.stateLabel));
      if (m.total) {
        row.appendChild(h('span', {
          class: m.passed >= m.total ? 'chip chip--ok' : 'chip chip--muted',
        }, 'выполнено ' + m.passed + ' из ' + m.total));
      }
    }
    return row;
  }

  /** «Согласовать ТЗ и план» — одно решение на обе части (K1: spec_approve). */
  function specApproveButton() {
    const approve = h('button', {
      type: 'button', class: 'btn btn--primary btn--sm task-plan__approve',
      'data-action': 'spec-approve', title: SPEC_HINTS.approve,
    }, icon('check-all', { size: 12 }), 'Согласовать ТЗ и план');
    approve.addEventListener('click', () => approveSpec(approve));
    return approve;
  }

  /** Согласование с подтверждением, если в плане остались спорные пункты. */
  async function approveSpec(btn) {
    const disputed = model.present ? model.disputed : 0;
    let allowDisputed = false;
    if (disputed > 0) {
      const ok = await ask({
        title: 'В плане есть спорные пункты',
        text: 'Спорных: ' + disputed + ' из ' + model.total + '. Если согласовать ТЗ и план сейчас, '
          + 'они уйдут в работу как есть — расхождение останется видно в пакете. Продолжить?',
        confirmLabel: 'Согласовать с расхождениями',
        cancelLabel: 'Вернуться к пунктам',
        danger: false,
      });
      if (!ok) return;
      allowDisputed = true;
    }
    await send('spec_approve', allowDisputed ? { allow_disputed: true } : {}, btn,
      allowDisputed ? 'ТЗ и план согласованы с расхождениями — работа уходит исполнителям'
        : 'ТЗ и план согласованы — работа уходит исполнителям');
  }

  /** «Согласовать план»: при спорных — подтверждение с числом и последствием. */
  async function approvePlan(m, btn) {
    let allowDisputed = false;
    if (m.needsDisputedOk) {
      const ok = await ask({
        title: 'В плане есть спорные пункты',
        text: 'Спорных: ' + m.disputed + ' из ' + m.total + '. Если согласовать сейчас, они уйдут в работу '
          + 'как есть — расхождение останется видно в пакете. Продолжить?',
        confirmLabel: 'Согласовать с расхождениями',
        cancelLabel: 'Вернуться к пунктам',
        danger: false,
      });
      if (!ok) return;
      allowDisputed = true;
    }
    const body = allowDisputed ? { allow_disputed: true } : {};
    await send('plan_approve', body, btn,
      allowDisputed ? 'План согласован с расхождениями — можно собрать пакет'
        : 'План согласован — шаги уходят в работу');
  }

  /* ── ветки работы (Д43): «Да / Нет / Свой вариант» ──────────────────── */

  function branchesBlock(m) {
    const box = h('div', { class: 'task-plan__branches', 'data-plan-branches': String(m.branches.length) });
    box.appendChild(h('div', { class: 'task-plan__cap' },
      'Ветки работы — подзадачи появятся только после «да»'));
    const list = h('ol', { class: 'proposal__list task-plan__branch-list' });
    for (const branch of m.branches) {
      list.appendChild(branchRow(branch));
    }
    box.appendChild(list);
    return box;
  }

  /** Статус ветки плана → решение в словах карточки предложения (reuse). */
  function branchRow(branch) {
    const decision = { accepted: 'yes', declined: 'no', custom: 'custom' }[branch.status] || 'pending';
    const meta = branchMeta({ decision });
    const row = h('li', {
      class: 'proposal__branch proposal__branch--' + meta.decision + ' task-plan__branch',
      'data-plan-branch': branch.id,
      'data-branch-decision': meta.decision,
    });
    row.appendChild(h('div', { class: 'proposal__branch-head' },
      h('div', { class: 'proposal__branch-title' }, branch.title),
      h('span', { class: 'chip chip--' + meta.tone + ' proposal__branch-state' },
        meta.label)));
    if (branch.customText) {
      row.appendChild(h('div', { class: 'proposal__branch-custom' },
        h('span', { class: 'proposal__cap' }, 'Ваш вариант'),
        h('div', { class: 'proposal__branch-custom-text' }, branch.customText)));
    }
    if (branch.taskId) {
      row.appendChild(h('div', { class: 'proposal__branch-meta small muted' },
        h('span', null, 'задача: '),
        h('a', { class: 'proposal__branch-task', href: taskHref(roomId, branch.taskId),
          title: 'Открыть задачу по ветке' }, shortId(branch.taskId))));
    }
    if (branch.canDecide) {
      const acts = h('div', { class: 'proposal__branch-actions', role: 'group',
        'aria-label': 'Решение по ветке: ' + branch.title });
      const yes = h('button', {
        type: 'button', class: 'btn btn--primary btn--sm proposal__branch-act',
        'data-action': 'plan-branch-yes', 'data-branch-id': branch.id,
        'aria-pressed': decision === 'yes' ? 'true' : 'false',
        title: 'Ветка войдёт в план: по ней создадут подзадачу после согласования',
      }, icon('check', { size: 11 }), 'Да');
      yes.addEventListener('click', () => send('branch_decide',
        { branch_id: branch.id, decision: 'yes' }, yes,
        'Ветка принята: ' + branch.title));
      const no = h('button', {
        type: 'button', class: 'btn btn--secondary btn--sm proposal__branch-act',
        'data-action': 'plan-branch-no', 'data-branch-id': branch.id,
        'aria-pressed': decision === 'no' ? 'true' : 'false',
        title: 'Ветка не войдёт в план — подзадачу по ней не создадут',
      }, icon('close', { size: 11 }), 'Нет');
      no.addEventListener('click', () => send('branch_decide',
        { branch_id: branch.id, decision: 'no' }, no,
        'Ветка отклонена: ' + branch.title));
      acts.appendChild(yes);
      acts.appendChild(no);
      acts.appendChild(branchCustom(branch));
      row.appendChild(acts);
    }
    return row;
  }

  /** «Свой вариант» по ветке — поле с диктовкой, отправка `branch_decide custom`. */
  function branchCustom(branch) {
    const wrap = h('div', { class: 'task-plan__answer' });
    const openBtn = h('button', {
      type: 'button', class: 'btn btn--ghost btn--sm task-plan__answer-open',
      'data-action': 'plan-branch-custom', 'data-branch-id': branch.id, 'aria-expanded': 'false',
      title: 'Напишите, как разложить работу иначе — руководитель пересоберёт ветку',
    }, icon('edit', { size: 11 }), 'Свой вариант');
    const ta = h('textarea', {
      class: 'textarea task-plan__input', rows: 2,
      placeholder: 'Свой вариант по ветке: текстом или диктовкой…',
      'aria-label': 'Свой вариант по ветке плана',
    });
    const sendBtn = h('button', {
      type: 'button', class: 'btn btn--primary btn--sm task-plan__send',
      'data-action': 'plan-branch-custom-send', 'data-branch-id': branch.id,
      title: 'Отправить свой вариант по ветке',
    }, icon('send', { size: 11 }), 'Отправить');
    const submit = () => {
      const text = String(ta.value || '').trim();
      if (!text) {
        if (typeof ta.focus === 'function') ta.focus();
        toast('Напишите свой вариант — пустое поле отправить нельзя', 'warn');
        return;
      }
      send('branch_decide', { branch_id: branch.id, decision: 'custom', text }, sendBtn,
        'Свой вариант по ветке отправлен руководителю');
    };
    sendBtn.addEventListener('click', submit);
    ta.addEventListener('keydown', (ev) => {
      if (ev && ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) { ev.preventDefault(); submit(); }
    });
    const form = h('div', { class: 'task-plan__form', hidden: true },
      h('div', { class: 'task-plan__form-row' }, ta),
      h('div', { class: 'task-plan__form-row task-plan__form-row--send' }, sendBtn));
    openBtn.addEventListener('click', () => {
      const opening = form.hasAttribute('hidden');
      if (opening) form.removeAttribute('hidden');
      else form.setAttribute('hidden', '');
      openBtn.setAttribute('aria-expanded', opening ? 'true' : 'false');
      if (opening) { try { ta.focus({ preventScroll: true }); } catch { /* старый браузер */ } }
    });
    wrap.appendChild(openBtn);
    wrap.appendChild(form);
    return wrap;
  }

  /* ── «Утверждённый пакет» (Д40) ─────────────────────────────────────── */

  function packageBlock() {
    const box = h('div', { class: 'task-plan__package', 'data-plan-package': '' });
    box.appendChild(h('div', { class: 'task-plan__cap' }, 'Утверждённый пакет'));
    const filesHost = h('div', { class: 'task-plan__package-files' });
    const handoverHost = h('div', { class: 'task-plan__handover' });
    const status = h('div', { class: 'small muted task-plan__package-state' }, 'Загружаю пакет…');
    box.appendChild(status);
    box.appendChild(filesHost);
    box.appendChild(handoverHost);
    // Куда пакет уже передан — из пакета (переживает перерисовку страницы).
    const sentHost = h('div', { class: 'task-plan__handover-sent' });
    box.appendChild(sentHost);

    let pkg = null;
    // Комнаты для передачи: сначала из памяти страницы (`ctx.store.rooms`), при
    // отсутствии — один вызов `/api/rooms`.
    let fetchedRooms = [];
    let roomsAsked = false;

    function roomsOf() {
      const passed = Array.isArray(o.rooms) ? o.rooms.filter((r) => r && txt(r.id, 32)) : [];
      if (passed.length) return passed;
      return fetchedRooms.filter((r) => r && txt(r.id, 32));
    }

    function renderNoRooms() {
      handoverHost.appendChild(h('div', { class: 'small muted' },
        'Других комнат в этом приложении нет — передавать некуда.'));
    }

    function paint() {
      const p = packageModel(pkg);
      filesHost.replaceChildren();
      status.replaceChildren();
      if (p.files.length) {
        status.appendChild(h('span', null,
          'Файлов: ' + p.files.length + ' · только согласованное, журнал обсуждения — целиком'));
        filesHost.appendChild(h('ul', { class: 'task-plan__files' },
          p.files.map((f) => h('li', { class: 'task-plan__file' },
            h('a', {
              class: 'task-plan__file-link',
              href: (api && typeof api.fileUrl === 'function') ? api.fileUrl(f.path)
                : '/api/file?path=' + encodeURIComponent(f.path),
              title: 'Открыть файл пакета: ' + f.name,
            }, icon('file', { size: 11 }), ' ' + f.name)))));
      } else {
        status.appendChild(h('span', null, 'Пакет ещё не собран: файлы появятся после сборки.'));
        const build = h('button', {
          type: 'button', class: 'btn btn--secondary btn--sm task-plan__build',
          'data-action': 'plan-package-build', title: PLAN_HINTS.build,
        }, icon('archive', { size: 11 }), 'Собрать пакет');
        build.addEventListener('click', async () => {
          const res = await send('package_build', {}, build,
            'Пакет собран: утверждённый план и журнал обсуждения');
          if (res) { pkg = res.package || pkg; load(); }
        });
        filesHost.appendChild(build);
      }
      paintSent(p);
      paintHandover();
    }

    /** Строки «передано в комнату … · задача …» — из пакета, не из памяти узла. */
    function paintSent(p) {
      sentHost.replaceChildren();
      for (const h0 of p.handovers || []) {
        const label = roomLabel(h0.roomId) || h0.roomId || 'другая комната';
        const line = h('div', { class: 'task-plan__handover-done small' },
          icon('check', { size: 11 }),
          h('span', null, ' передано в комнату «' + label + '»'));
        if (h0.taskId) {
          line.appendChild(h('span', null, ' · задача: '));
          line.appendChild(h('a', {
            class: 'task-plan__file-link', href: taskHref(h0.roomId || roomId, h0.taskId),
            title: 'Открыть задачу с пакетом',
          }, shortId(h0.taskId)));
        }
        sentHost.appendChild(line);
      }
    }

    /** Название комнаты по id — из того же списка, что и выбор. */
    function roomLabel(id) {
      const key = txt(id, 32);
      const hit = roomsOf().find((r) => txt(r.id, 32) === key);
      return hit ? txt(hit.title, 80) : '';
    }

    /** «Передать в комнату…» — селект комнат и одна кнопка. */
    function paintHandover() {
      handoverHost.replaceChildren();
      const rooms = roomsOf();
      const options = rooms.filter((r) => txt(r.id, 32) && txt(r.id, 32) !== roomId);
      if (!options.length && !roomsAsked) {
        // Комнат ещё нет в памяти страницы — спросим один раз, чтобы не
        // показывать «передавать некуда» там, где комнаты есть.
        roomsAsked = true;
        if (api && typeof api.get === 'function') {
          api.get('/api/rooms').then((res) => {
            const list = Array.isArray(res) ? res : (res && Array.isArray(res.rooms) ? res.rooms : []);
            if (list.length) { fetchedRooms = list; paintHandover(); }
            else renderNoRooms();
          }).catch(() => renderNoRooms());
          return;
        }
      }
      if (!options.length) { renderNoRooms(); return; }
      const select = h('select', { class: 'select task-plan__room', 'aria-label': 'Комната для передачи пакета' },
        options.map((r) => h('option', { value: txt(r.id, 32) }, txt(r.title, 80) || txt(r.id, 32))));
      const btn = h('button', {
        type: 'button', class: 'btn btn--secondary btn--sm task-plan__handover-btn',
        'data-action': 'plan-package-handover', title: PLAN_HINTS.handover,
      }, icon('arrow-right', { size: 11 }), 'Передать в комнату…');
      btn.addEventListener('click', async () => {
        const room = txt(select.value, 32);
        if (!room) { toast('Выберите комнату для передачи', 'warn'); return; }
        const label = txt((options.find((r) => txt(r.id, 32) === room) || {}).title, 80) || room;
        const res = await send('package_handover', { room_id: room }, btn,
          'Пакет передан в комнату «' + label + '» — там создана задача, работа не запускается');
        if (res && res.package) {
          // Передача запомнилась в пакете — рисуем из него, а не из этого узла:
          // страница перерисовывается, и ссылка на задачу должна остаться.
          pkg = res.package;
          paint();
        } else if (res && res.task_id) {
          paintSent({ handovers: [{ roomId: room, taskId: res.task_id, at: 0 }] });
        }
      });
      handoverHost.appendChild(h('div', { class: 'task-plan__handover-row' }, select, btn));
    }

    async function load() {
      if (!api || typeof api.get !== 'function') return;
      try {
        pkg = await api.get(base + '/package');
        paint();
      } catch (err) {
        // Причина названа — не тупик: пакет собирается кнопкой ниже.
        status.textContent = 'Пакет не загрузился: ' + ((err && err.message) || 'нет связи') + '. Попробуйте собрать его.';
        paintHandover();
      }
    }

    load();
    return box;
  }
}

export default { buildTaskPlan, PLAN_CSS, PLAN_HINTS };
