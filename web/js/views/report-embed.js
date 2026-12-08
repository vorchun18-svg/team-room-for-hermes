/**
 * report-embed.js — интерактивный отчёт задачи на странице задачи.
 *
 * Волна 35 (Д85). Отчёт строится по РЕЗУЛЬТАТУ задачи, а не по ходу работы.
 * Контракт `GET /api/requests/{id}/report`:
 *
 *   {state: 'ready'|'ask'|'none',
 *    source: {kind: 'spec'|'file'|'svod', label, path},
 *    report: {id, title, tabs[], spec, source,
 *             built_from: {kind, label, path, hash}} | null,
 *    question: {text, candidates: [{kind, label, path}]} | null,
 *    why, explain}
 *
 * Экран:
 *   * `ready` — вверху плашка «Построен по: <источник>» (+ путь мелко) и кнопка
 *     «Это не тот результат»: кандидаты (файлы, «Итоговый свод», «Строка ТЗ») и
 *     поле «Написать, что считать результатом» → `report_set_source` /
 *     `report_ask_answer` → перерисовка;
 *   * `ask` — карточка-вопрос «Что считать результатом этой задачи?» с теми же
 *     кандидатами, общим полем с диктовкой (`equipField`) и кнопкой
 *     «Построить отчёт»;
 *   * `none` — понятное объяснение и «Построить отчёт» (это не ошибка и не
 *     «такой страницы нет»).
 *
 * Вкладки о ходе работы («Решения», «Этапы», «Кто чем занят», «Вопросы»,
 * «Ход работы», «Файлы-процесс») не рисуются, даже если их прислал старый
 * сервер: `report-result.js` вычищает их из спецификации до отрисовки.
 *
 * Действия идут общим `api.post` на `/api/requests/{id}/actions`.
 */

import { h } from '../util.js';
import { icon } from '../icons.js';
import { fileUrl } from '../api.js';
import { ensureCss, skeleton, errorBanner, field } from '../ui.js';
import { errorText, notFoundText, REPORT_RU } from '../text-ru.js';
import { filterReportSpec, reportCandidates, sourceOf } from './report-result.js';

const STYLE_SPEC = ['css/report.css', 'css/report-charts.css', 'css/view-request-parts.css'];

/** Короткий кэш состояния: страница задачи опрашивается, лишний GET не нужен. */
const CACHE = new Map();
const CACHE_TTL_MS = 15000;

/** Точная причина ошибки отчёта: путь файла, строка JSON, замечания проверки. */
export function reportErrorDetail(err) {
  const details = (err && err.details) || {};
  const inner = (details.error && details.error.detail) || details;
  const parts = [];
  if (inner && inner.path) parts.push(`файл: ${inner.path}`);
  const list = Array.isArray(inner && inner.errors) ? inner.errors : [];
  for (const item of list.slice(0, 3)) {
    if (typeof item === 'string' && item.trim()) parts.push(item.trim());
    else if (item && typeof item === 'object' && (item.message || item.path)) {
      parts.push([item.path, item.message].filter(Boolean).join(' — '));
    }
  }
  if (!parts.length && err && err.message) parts.push(String(err.message));
  return parts.join(' · ');
}

/** Спецификация reportkit: готовый spec сервера или вкладки `tabs`. */
function specFromReport(report) {
  const r = report && typeof report === 'object' ? report : {};
  if (r.spec && Array.isArray(r.spec.blocks) && r.spec.blocks.length) return r.spec;
  const tabs = Array.isArray(r.tabs) ? r.tabs.filter((tab) => tab && Array.isArray(tab.blocks)) : [];
  const blocks = tabs.length
    ? [{ type: 'tabs', tabs: tabs.map((tab) => ({ title: String(tab.title || 'Часть'), blocks: tab.blocks })) }]
    : [{ type: 'callout', tone: 'info', md: 'В отчёте пока нет блоков.' }];
  return { version: 1, title: String(r.title || 'Отчёт'), blocks };
}

/** Старое поле `report.source` (строка) — по-русски, без техники. */
function legacySourceLabel(value) {
  const key = String(value || '');
  if (key === 'registry') return 'Отчёт команды';
  if (key === 'built') return 'Собран приложением из результата задачи';
  if (key === 'import') return 'Собран из файла Markdown';
  return '';
}

/**
 * Нарисовать блок отчёта.
 * @param {object} detail деталь задачи
 * @param {object} ctx `ctx.api` обязателен; `ctx.renderKit(holder, spec, opts)` —
 *   необязательная точка подмены рендерера (приёмка и node-тесты).
 * @returns {HTMLElement|null}
 */
export function renderReportEmbed(detail, ctx) {
  if (!detail || !detail.id) return null;
  const rid = String(detail.id);
  const api = ctx && ctx.api;
  if (!api || typeof api.get !== 'function') return null;

  const section = h('section', {
    class: 'card rp-embed', 'data-rp': 'report', 'aria-label': 'Отчёт по результату',
  });

  const titleEl = h('h2', { class: 'rp-embed__title' }, 'Отчёт по результату');
  const subEl = h('p', { class: 'rp-embed__sub small muted' }, REPORT_RU.explain);
  const titleBox = h('div', { class: 'rp-embed__titles' },
    h('div', { class: 'rp-embed__kicker small muted' }, REPORT_RU.kicker),
    titleEl, subEl);
  const head = h('div', { class: 'rp-embed__head' }, titleBox);
  section.appendChild(head);

  const bannerSlot = h('div', { class: 'rp-embed__banner-slot' });
  const pickSlot = h('div', { class: 'rp-embed__pick-slot' });
  const body = h('div', { class: 'rp-embed__body' });
  section.appendChild(bannerSlot);
  section.appendChild(pickSlot);
  section.appendChild(body);

  let payload = null;
  let loading = false;
  let pickOpen = false;
  let choice = null;          // выбранный кандидат {kind,label,path}
  let draft = '';             // набранный текст «что считать результатом»
  let pickField = null;       // контрол поля (создаётся при отрисовке панели)

  const toast = (text, kind) => {
    if (typeof ctx.toast === 'function') ctx.toast(text, kind || 'ok');
  };

  const setHeader = (title) => {
    if (title) titleEl.textContent = String(title);
    subEl.textContent = REPORT_RU.explain;
  };

  function showSkeleton() {
    body.textContent = '';
    body.setAttribute('aria-busy', 'true');
    body.appendChild(skeleton(4));
  }

  /* ───────────────────────────── плашка «Построен по» ───────────────── */

  function sourceBar() {
    const source = sourceOf(payload);
    const label = source.label
      || legacySourceLabel(payload && payload.report && payload.report.source)
      || 'Источник';
    const bar = h('div', {
      class: 'rp-src', 'data-report-source': source.kind || '', 'data-built-label': label,
    });
    const main = h('div', { class: 'rp-src__main' },
      h('div', { class: 'rp-src__line' },
        h('span', { class: 'rp-src__cap small muted' }, REPORT_RU.builtFrom + ':'),
        h('strong', { class: 'rp-src__label' }, ' ' + label)),
      source.path && source.path !== label
        ? h('div', { class: 'rp-src__path small muted', title: source.path }, source.path)
        : null,
      source.clean === false
        ? h('div', { class: 'rp-src__draft small muted', 'data-report-draft': '1',
          title: 'В исходном файле остались пометки черновика' }, REPORT_RU.draftNote)
        : null);
    bar.appendChild(main);
    bar.appendChild(h('button', {
      type: 'button', class: 'btn btn--secondary rp-src__btn', 'data-action': 'report-not-this',
      'aria-expanded': pickOpen ? 'true' : 'false',
      title: REPORT_RU.notThisHint,
      onclick: () => { pickOpen = !pickOpen; paintPick(); },
    }, icon('arrow-swap', { size: 14 }), h('span', {}, REPORT_RU.notThis)));
    return bar;
  }

  /* ───────────────────── кандидаты и поле «что считать» ─────────────── */

  /** Поле ввода с общей диктовкой (D1, `equipField`) — как в других местах. */
  function makeField(placeholder) {
    const ta = h('textarea', {
      class: 'textarea rp-pick__input', rows: 3,
      placeholder, 'aria-label': REPORT_RU.field,
      'data-field-hint': REPORT_RU.fieldHint,
    });
    ta.value = draft;
    ta.addEventListener('input', () => { draft = String(ta.value || ''); });
    const wrap = field({ control: ta, hint: REPORT_RU.fieldHint });
    wrap.classList.add('rp-pick__field');
    // Диктовка — лениво: без неё поле остаётся обычным и экран не падает.
    void (async () => {
      try {
        const mod = await import('../dictation.js');
        if (mod && typeof mod.equipField === 'function') {
          mod.equipField(ta, {
            box: false, counter: true, api,
            room: ctx.room && ctx.room.id ? ctx.room.id : '', rid, toast,
          });
        }
      } catch { /* старый браузер/тесты: поле без микрофона */ }
    })();
    return { wrap, ta };
  }

  function candidateButton(cand) {
    const checked = choice && choice.kind === cand.kind && choice.path === cand.path
      && choice.label === cand.label;
    const btn = h('button', {
      type: 'button',
      class: 'rp-pick__item' + (checked ? ' is-chosen' : ''),
      role: 'radio', 'aria-checked': checked ? 'true' : 'false',
      'data-kind': cand.kind, 'data-label': cand.label,
      'data-path': cand.path || '',
    }, h('span', { class: 'rp-pick__mark', 'aria-hidden': 'true' }),
    h('span', { class: 'rp-pick__name' }, cand.label),
    cand.path ? h('span', { class: 'rp-pick__path small muted' }, cand.path) : null);
    return btn;
  }

  /** Панель выбора источника. Одна и та же для `ready` и `ask`. */
  function paintPick() {
    pickSlot.textContent = '';
    if (!pickOpen) return;
    const ask = String((payload && payload.state) || '') === 'ask';
    const q = payload && payload.question && typeof payload.question === 'object'
      ? payload.question : null;
    const cands = reportCandidates(payload, detail);
    if (choice && !cands.some((c) => c.kind === choice.kind && c.path === choice.path
      && c.label === choice.label)) choice = null;

    const panel = h('div', {
      class: 'rp-pick', 'data-pick': ask ? 'ask' : 'ready',
      'data-report-ask': ask ? '1' : null,
    });
    if (ask) {
      // В состоянии ask это и есть карточка-вопрос: один заголовок, причина,
      // кандидаты, поле и кнопка — без второго дубля ниже.
      panel.appendChild(h('div', { class: 'rp-pick__cap-row' },
        h('strong', { class: 'rp-pick__title' }, REPORT_RU.askTitle)));
      // Сервер присылает тот же вопрос в `text` и полезную подсказку в `hint`.
      // Показываем подсказку; одинаковый с заголовком текст не дублируем.
      const whyText = String((q && (q.hint || q.text)) || REPORT_RU.askWhy).trim();
      if (whyText && whyText !== REPORT_RU.askTitle) {
        panel.appendChild(h('p', { class: 'rp-pick__why' }, whyText));
      }
    } else {
      panel.appendChild(h('div', { class: 'rp-pick__cap-row' },
        h('strong', { class: 'rp-pick__title' }, REPORT_RU.pickTitle),
        h('button', {
          type: 'button', class: 'btn btn--ghost btn--icon rp-pick__close',
          'aria-label': 'Свернуть выбор источника', title: 'Свернуть',
          onclick: () => { pickOpen = false; paintPick(); },
        }, icon('close', { size: 12 }))));
      if (q && q.text) {
        panel.appendChild(h('p', { class: 'rp-pick__why' }, String(q.text)));
      }
    }
    panel.appendChild(h('p', { class: 'rp-pick__hint small muted' }, REPORT_RU.pickHint));

    const list = h('div', {
      class: 'rp-pick__list', role: 'radiogroup', 'aria-label': 'Источники результата',
    });
    const nodes = [];
    for (const cand of cands) {
      const btn = candidateButton(cand);
      nodes.push(btn);
      btn.addEventListener('click', () => {
        choice = cand;
        for (const node of nodes) {
          node.setAttribute('aria-checked', node === btn ? 'true' : 'false');
          node.classList.toggle('is-chosen', node === btn);
        }
      });
      list.appendChild(btn);
    }
    panel.appendChild(list);

    pickField = makeField(REPORT_RU.field);
    panel.appendChild(pickField.wrap);

    const errLine = h('div', { class: 'rp-pick__err small hidden', role: 'alert' });
    const apply = h('button', {
      type: 'button', class: 'btn btn--primary rp-pick__apply',
      'data-action': ask ? 'report-build' : 'report-rebuild',
      title: ask ? 'Собрать отчёт по выбранному результату'
        : 'Пересобрать отчёт по выбранному источнику',
    }, icon(ask ? 'sparkles' : 'refresh', { size: 14 }),
    h('span', {}, ask ? REPORT_RU.build : REPORT_RU.rebuild));
    const send = h('button', {
      type: 'button', class: 'btn btn--secondary rp-pick__send',
      'data-action': 'report-send-answer', title: REPORT_RU.fieldHint,
    }, icon('send', { size: 14 }), h('span', {}, REPORT_RU.send));
    const actions = h('div', { class: 'rp-pick__actions' }, apply, send);

    const fail = (text) => {
      errLine.textContent = text || '';
      errLine.classList.toggle('hidden', !text);
    };
    const busy = (on) => { apply.disabled = on; send.disabled = on; };

    apply.addEventListener('click', () => {
      const text = String(pickField.ta.value || '').trim();
      if (text) { submitAnswer(text, busy, fail); return; }
      if (choice) { submitSource(choice, busy, fail); return; }
      if (ask) { build(busy, fail); return; }
      fail(REPORT_RU.chooseFirst);
    });
    send.addEventListener('click', () => {
      const text = String(pickField.ta.value || '').trim();
      if (!text) { fail(REPORT_RU.chooseFirst); return; }
      submitAnswer(text, busy, fail);
    });

    panel.appendChild(actions);
    panel.appendChild(errLine);
    pickSlot.appendChild(panel);
  }

  /* ─────────────────────────────── состояния ────────────────────────── */

  /** Готовый отчёт: плашка источника + вкладки результата. */
  async function renderReady(state) {
    const report = state && state.report ? state.report : null;
    if (!report) {
      renderNone(state && state.state === 'none' ? state : { state: 'none' },
        'Сервер не отдал отчёт, хотя состояние «готов».');
      return;
    }
    body.textContent = '';
    body.removeAttribute('aria-busy');
    bannerSlot.textContent = '';
    setHeader(report.title || 'Отчёт по результату');
    bannerSlot.appendChild(sourceBar());
    // W35-fix2: после ответа на вопрос карточка-вопрос больше не висит под
    // готовым отчётом (дубль вопроса). Панель выбора остаётся только если её
    // открыл человек кнопкой «Это не тот результат».
    if (pickOpen) paintPick();
    else pickSlot.textContent = '';

    if (report.kind === 'html') {
      const iframe = h('iframe', {
        class: 'rp-embed__frame',
        src: String(report.url || fileUrl(report.path || '')),
        sandbox: 'allow-scripts',
        loading: 'lazy',
        referrerpolicy: 'no-referrer',
        title: String(report.title || 'Отчёт по результату'),
      });
      body.classList.add('rp-embed__body--html');
      body.appendChild(iframe);
      return;
    }

    body.classList.remove('rp-embed__body--html');
    const filtered = filterReportSpec(specFromReport(report));
    if (filtered.dropped > 0 && filtered.keptTabs === 0) {
      body.appendChild(processOnlyCard());
      return;
    }

    for (const href of STYLE_SPEC) ensureCss(href);
    const holder = h('div', { class: 'rp-embed__report' });
    body.appendChild(holder);
    await paintReport(holder, filtered.spec);
    if (Array.isArray(report.warnings) && report.warnings.length) {
      bannerSlot.appendChild(h('div', {
        class: 'banner banner--warn rp-embed__banner', role: 'status',
      }, icon('warning', { size: 14 }), h('div', { class: 'banner__text' },
        'Отчёт собран с замечаниями: ' + String(report.warnings[0]).slice(0, 200))));
    }
  }

  /** Рендерер reportkit: обычный или подменённый (node-тесты, приёмка). */
  async function paintReport(holder, spec) {
    const custom = ctx && typeof ctx.renderKit === 'function' ? ctx.renderKit : null;
    if (custom) { custom(holder, spec, { fileUrl }); return; }
    const mod = await import('../report/index.js');
    if (typeof mod.renderReport !== 'function') throw new Error('Рендерер отчётов не загрузился');
    mod.renderReport(holder, spec, { fileUrl });
  }

  /** Старый отчёт был только про процесс: показываем это словами и «Построить». */
  function processOnlyCard() {
    const box = h('div', { class: 'rp-embed__empty rp-embed__process' });
    box.appendChild(h('p', { class: 'rp-embed__explain' }, REPORT_RU.processOnly));
    const actions = h('div', { class: 'empty__actions rp-embed__actions' });
    actions.appendChild(h('button', {
      type: 'button', class: 'btn btn--primary', onclick: () => build(),
    }, icon('sparkles', { size: 14 }), h('span', {}, REPORT_RU.build)));
    box.appendChild(actions);
    return box;
  }

  /** `ask`: карточка-вопрос «что считать результатом» вместо отчёта. */
  function renderAsk(state) {
    body.textContent = '';
    body.removeAttribute('aria-busy');
    body.classList.remove('rp-embed__body--html');
    setHeader('Отчёт по результату');
    bannerSlot.textContent = '';
    pickOpen = true;
    paintPick();
  }

  /** `none`: отчёта по результату ещё нет — не ошибка и не тупик. */
  function renderNone(state, extraReason) {
    body.textContent = '';
    body.removeAttribute('aria-busy');
    body.classList.remove('rp-embed__body--html');
    pickOpen = false;
    paintPick();
    bannerSlot.textContent = '';
    setHeader(REPORT_RU.noneTitle);

    const box = h('div', { class: 'rp-embed__empty' });
    box.appendChild(h('p', { class: 'rp-embed__explain' },
      String((state && state.explain) || REPORT_RU.noneWhy)));
    const why = String((state && state.why) || extraReason || '');
    if (why) box.appendChild(h('p', { class: 'small muted rp-embed__why' }, why));
    if (state && state.result_missing) {
      box.appendChild(h('p', { class: 'small muted' }, REPORT_RU.askWhy));
    }
    const actions = h('div', { class: 'empty__actions rp-embed__actions' });
    if (!state || state.can_build !== false) {
      actions.appendChild(h('button', {
        type: 'button', class: 'btn btn--primary', onclick: () => build(),
      }, icon('sparkles', { size: 14 }), h('span', {}, REPORT_RU.build)));
    }
    actions.appendChild(h('button', {
      type: 'button', class: 'btn btn--ghost', onclick: () => load(true),
    }, h('span', {}, 'Обновить')));
    box.appendChild(actions);
    body.appendChild(box);
  }

  /**
   * Пустой отчёт старого образца (`report_empty`): объяснение и «Построить».
   * Не ошибка и точно не «задача не найдена» — причина называется словами.
   */
  function renderEmptyReport(err) {
    const reason = (err && err.details && err.details.reason)
      || (err && err.message) || 'в отчёте ноль блоков';
    setHeader('Отчёт пуст — 0 блоков');
    body.textContent = '';
    body.removeAttribute('aria-busy');
    bannerSlot.textContent = '';
    pickSlot.textContent = '';
    const box = h('div', { class: 'rp-embed__empty' });
    box.appendChild(h('p', { class: 'rp-embed__explain' },
      'Отчёт собран, но в нём ноль блоков: заголовок есть, данных нет. '
      + 'Так бывает, когда результат ещё не зафиксирован.'));
    box.appendChild(h('p', { class: 'small muted' }, String(reason)));
    box.appendChild(h('div', { class: 'empty__actions rp-embed__actions' },
      h('button', { type: 'button', class: 'btn btn--primary', onclick: () => build() },
        icon('sparkles', { size: 14 }), h('span', {}, REPORT_RU.build)),
      h('button', { type: 'button', class: 'btn btn--ghost', onclick: () => load(true) },
        h('span', {}, 'Обновить'))));
    body.appendChild(box);
    const where = (err && err.details && err.details.path) ? String(err.details.path) : '';
    if (where) body.appendChild(h('p', { class: 'rp-embed__reason small muted' }, `Файл отчёта: ${where}`));
  }

  function showError(err) {
    body.textContent = '';
    body.removeAttribute('aria-busy');
    bannerSlot.textContent = '';
    pickSlot.textContent = '';
    pickOpen = false;
    // Старый сервер: пустой отчёт приходил кодом report_empty. Это не ошибка.
    if (err && err.code === 'report_empty') {
      renderEmptyReport(err);
      return;
    }
    const t = errorText(err);
    const banner = errorBanner({ message: t.message, code: t.code }, () => load(true));
    banner.classList.add('rp-embed__error');
    body.appendChild(banner);
    // 404 здесь означает «задачи нет», а не «отчёта нет» — и говорим именно это.
    if (err && (err.code === 'not_found' || err.status === 404)) {
      body.appendChild(h('p', { class: 'small muted' }, notFoundText(err)));
    } else {
      const exact = reportErrorDetail(err);
      if (exact && exact !== t.message) {
        body.appendChild(h('div', { class: 'rp-embed__reason small muted' }, exact));
      }
      body.appendChild(h('p', { class: 'small muted rp-embed__hint' },
        'Отчёт по результату не загрузился. Обновите страницу или попробуйте ещё раз.'));
    }
  }

  function apply() {
    const state = String((payload && payload.state) || '');
    if (state === 'ready') {
      renderReady(payload).catch((err) => showError(err));
    } else if (state === 'ask') {
      renderAsk(payload);
    } else if (state === 'none') {
      renderNone(payload);
    } else if (state === 'building') {
      body.textContent = '';
      body.setAttribute('aria-busy', 'true');
      setHeader('Отчёт собирается');
      body.appendChild(skeleton(3));
      bannerSlot.textContent = '';
      pickSlot.textContent = '';
      // Никакой второй сборки: ждём, пока сервер скажет «готов».
      const timer = setInterval(() => { load(true).catch(() => {}); }, 5000);
      const stop = () => clearInterval(timer);
      const observer = typeof MutationObserver === 'function'
        ? new MutationObserver(() => {
          if (!section.isConnected) { stop(); observer.disconnect(); }
        })
        : null;
      if (observer) observer.observe(document.body, { childList: true, subtree: true });
    } else {
      renderNone(payload || {}, 'Приложение не знает такого состояния отчёта.');
    }
  }

  async function load(force = false) {
    if (loading) return;
    const cached = CACHE.get(rid);
    if (!force && cached && Date.now() - cached.at < CACHE_TTL_MS) {
      payload = cached.payload;
      apply();
      return;
    }
    loading = true;
    showSkeleton();
    try {
      const data = await api.get(`/api/requests/${encodeURIComponent(rid)}/report`);
      payload = data && typeof data === 'object' ? data : { state: 'none' };
      CACHE.set(rid, { at: Date.now(), payload });
      if (payload.state !== 'ask') pickOpen = false;
      apply();
    } catch (err) {
      CACHE.delete(rid);
      showError(err);
    } finally {
      loading = false;
    }
  }

  /* ─────────────────────────────── действия ─────────────────────────── */

  function postAction(bodyObj) {
    return api.post(`/api/requests/${encodeURIComponent(rid)}/actions`, bodyObj);
  }

  /** «Построить отчёт»: сервер собирает отчёт по результату, модели не вызываются. */
  async function build(busy, fail) {
    if (busy) busy(true);
    if (fail) fail('');
    body.setAttribute('aria-busy', 'true');
    try {
      const res = await postAction({ action: 'report_build' });
      if (res && res.report) {
        payload = {
          state: 'ready', report: res.report,
          source: res.source || (res.report && res.report.built_from) || null,
          question: null, explain: res.explain || '',
        };
        CACHE.set(rid, { at: Date.now(), payload });
        await renderReady(payload);
        toast('Отчёт построен по результату', 'ok');
      } else if (res && (res.question || String(res.state) === 'ask')) {
        payload = {
          state: 'ask', question: res.question || null,
          source: res.source || null, explain: res.explain || '',
        };
        CACHE.set(rid, { at: Date.now(), payload });
        renderAsk(payload);
      } else {
        await load(true);
      }
    } catch (err) {
      if (fail) fail((err && err.message) || 'Не удалось построить отчёт');
      else showError(err);
    } finally {
      body.removeAttribute('aria-busy');
      if (busy) busy(false);
    }
  }

  /** Другой источник: `report_set_source` → перечитать состояние и перерисовать. */
  async function submitSource(cand, busy, fail) {
    if (busy) busy(true);
    if (fail) fail('');
    try {
      await postAction({
        action: 'report_set_source',
        kind: cand.kind, label: cand.label, path: cand.path || null,
      });
      toast('Источник выбран — отчёт пересобран', 'ok');
      choice = cand;
      await load(true);
    } catch (err) {
      if (fail) fail((err && err.message) || 'Не удалось выбрать источник');
      else showError(err);
    } finally {
      if (busy) busy(false);
    }
  }

  /** Своё определение результата словами: `report_ask_answer` → перерисовка. */
  async function submitAnswer(text, busy, fail) {
    if (busy) busy(true);
    if (fail) fail('');
    try {
      await postAction({ action: 'report_ask_answer', text });
      draft = '';
      toast('Записано, что считать результатом', 'ok');
      await load(true);
    } catch (err) {
      if (fail) fail((err && err.message) || 'Не удалось записать результат');
      else showError(err);
    } finally {
      if (busy) busy(false);
    }
  }

  load();
  return section;
}

export default renderReportEmbed;
