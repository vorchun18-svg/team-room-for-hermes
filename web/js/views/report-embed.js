/**
 * report-embed.js — интерактивный отчёт задачи на странице задачи (W33-R, K5).
 *
 * Что изменилось (Д60, Д70)
 * ------------------------
 * Раньше блок отчёта исчезал, если в реестре не было отчёта, а 404 реестра
 * показывался общим текстом «Задача не найдена — возможно, её убрали в архив».
 * Это вводило в заблуждение: задача на месте, отчёта просто нет.
 *
 * Теперь источник состояния — `GET /api/requests/{id}/report`, который для
 * существующей задачи ВСЕГДА отвечает 200:
 *   {state: ready|none|building, can_build, kind_hint, why, explain, report}
 * * `ready` — отчёт рисуется вкладками (reportkit); HTML-отчёт — в sandbox-iframe;
 * * `none`  — «Отчёта ещё нет»: объяснение, почему он нужен (или не нужен),
 *             кнопки «Построить» и «Превратить файл в отчёт»;
 * * неизвестное состояние — не ошибка и не тупик: текст без кнопок.
 *
 * «Построить» → `POST /api/requests/{id}/actions {action:"report_build"}` —
 * сервер собирает отчёт из данных задачи без вызова модели.
 * «Превратить файл в отчёт» → выбор файла (`POST /api/files/pick`) и
 * `report_import {path}`: Markdown из разрешённой папки → вкладки.
 */

import { h } from '../util.js';
import { icon } from '../icons.js';
import { fileUrl } from '../api.js';
import { ensureCss, skeleton, errorBanner } from '../ui.js';
import { errorText, notFoundText } from '../text-ru.js';

const STYLE_SPEC = ['css/report.css', 'css/report-charts.css'];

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

/** Спецификация reportkit из ответа K5: вкладки или готовый spec сервера. */
function specFromReport(report) {
  const r = report && typeof report === 'object' ? report : {};
  if (r.spec && Array.isArray(r.spec.blocks) && r.spec.blocks.length) return r.spec;
  const tabs = Array.isArray(r.tabs) ? r.tabs.filter((tab) => tab && Array.isArray(tab.blocks)) : [];
  const blocks = tabs.length
    ? [{ type: 'tabs', tabs: tabs.map((tab) => ({ title: String(tab.title || 'Часть'), blocks: tab.blocks })) }]
    : [{ type: 'callout', tone: 'info', md: 'В отчёте пока нет блоков.' }];
  return { version: 1, title: String(r.title || 'Отчёт'), blocks };
}

function sourceLabel(source) {
  if (source === 'registry') return 'Отчёт команды';
  if (source === 'built') return 'Собран приложением из данных задачи';
  if (source === 'import') return 'Собран из файла Markdown';
  return 'Таблицы, графики и связи';
}

export function renderReportEmbed(detail, ctx) {
  if (!detail || !detail.id) return null;
  const rid = String(detail.id);
  const api = ctx && ctx.api;
  if (!api || typeof api.get !== 'function') return null;

  const section = h('section', {
    class: 'card rp-embed', 'data-rp': 'report', 'aria-label': 'Интерактивный отчёт',
  });

  const titleEl = h('h2', { class: 'rp-embed__title' }, 'Интерактивный отчёт');
  const subEl = h('p', { class: 'rp-embed__sub small muted' }, 'Мини-приложение по задаче');
  const titleBox = h('div', { class: 'rp-embed__titles' },
    h('div', { class: 'rp-embed__kicker small muted' }, 'Интерактивный отчёт'),
    titleEl, subEl);
  // W33 P2-2: импорт файла живёт в шапке и доступен и у готового отчёта, а не
  // только пока отчёта нет. Слот пуст в состояниях, где импорт неуместен.
  const headTools = h('div', { class: 'rp-embed__tools' });
  const head = h('div', { class: 'rp-embed__head' }, titleBox, headTools);
  section.appendChild(head);

  const bannerSlot = h('div', { class: 'rp-embed__banner-slot' });
  const body = h('div', { class: 'rp-embed__body' });
  section.appendChild(bannerSlot);
  section.appendChild(body);

  let payload = null;
  let loading = false;

  const toast = (text, kind) => {
    if (typeof ctx.toast === 'function') ctx.toast(text, kind || 'ok');
  };

  const setHeader = (title, sub) => {
    if (title) titleEl.textContent = String(title);
    if (sub) subEl.textContent = String(sub);
  };

  function showSkeleton() {
    body.textContent = '';
    body.setAttribute('aria-busy', 'true');
    body.appendChild(skeleton(4));
  }

  /** W33 P2-2 / «без тупиков»: у готового отчёта тоже есть путь «Дополнить файлом». */
  function showImportAction(label) {
    headTools.replaceChildren(h('button', {
      class: 'btn btn--secondary rp-embed__import',
      type: 'button',
      title: 'Собрать отчёт из файла Markdown. Уже построенный отчёт заменится только после успешного импорта',
      onclick: () => importFile(),
    }, icon('paperclip', { size: 14 }), h('span', {}, label)));
  }

  function hideImportAction() {
    headTools.replaceChildren();
  }

  /** Показать готовый отчёт (вкладки reportkit или HTML-страница в sandbox). */
  async function renderReady(report) {
    body.textContent = '';
    body.removeAttribute('aria-busy');
    bannerSlot.textContent = '';
    if (!report) {
      renderNone({ why: 'Сервер не отдал отчёт, хотя состояние «готов».' });
      return;
    }
    setHeader(report.title || 'Отчёт', sourceLabel(report.source));
    showImportAction('Дополнить файлом');
    if (report.kind === 'html') {
      const iframe = h('iframe', {
        class: 'rp-embed__frame',
        src: String(report.url || fileUrl(report.path || '')),
        sandbox: 'allow-scripts',
        loading: 'lazy',
        referrerpolicy: 'no-referrer',
        title: String(report.title || 'Интерактивный отчёт'),
      });
      body.classList.add('rp-embed__body--html');
      body.appendChild(iframe);
      return;
    }
    body.classList.remove('rp-embed__body--html');
    for (const href of STYLE_SPEC) ensureCss(href);
    const mod = await import('../report/index.js');
    if (typeof mod.renderReport !== 'function') throw new Error('Рендерер отчётов не загрузился');
    const holder = h('div', { class: 'rp-embed__report' });
    body.appendChild(holder);
    mod.renderReport(holder, specFromReport(report), { fileUrl });
    if (Array.isArray(report.warnings) && report.warnings.length) {
      bannerSlot.appendChild(h('div', {
        class: 'banner banner--warn rp-embed__banner', role: 'status',
      }, icon('warning', { size: 14 }), h('div', { class: 'banner__text' },
        'Отчёт собран с замечаниями: ' + String(report.warnings[0]).slice(0, 200))));
    }
  }

  /**
   * Состояние «Отчёта ещё нет» — не ошибка.
   * @param {object} state ответ K5
   * @param {boolean} [unknown] неизвестное состояние: без кнопок (правило волны 33)
   */
  function renderNone(state, unknown = false) {
    body.textContent = '';
    body.removeAttribute('aria-busy');
    body.classList.remove('rp-embed__body--html');
    hideImportAction();
    const hint = state && state.kind_hint === 'complex' ? 'complex'
      : state && state.kind_hint === 'simple' ? 'simple' : '';
    setHeader('Отчёта ещё нет', hint === 'complex'
      ? 'Задача сложная — отчёт поможет разобрать её по частям'
      : 'У задачи пока нет интерактивного отчёта');

    const box = h('div', { class: 'rp-embed__empty' });
    const explain = String((state && state.explain) || '');
    if (explain) box.appendChild(h('p', { class: 'rp-embed__explain' }, explain));
    const why = String((state && state.why) || '');
    if (why) box.appendChild(h('p', { class: 'small muted rp-embed__why' }, why));
    if (hint === 'simple') {
      box.appendChild(h('p', { class: 'small muted' },
        'Для простой задачи отчёт не обязателен: достаточно свода.'));
    }
    if (unknown) {
      box.appendChild(h('p', { class: 'small muted' },
        'Приложение не знает такого состояния отчёта — обновите страницу. Кнопок нет, чтобы не сделать лишнего.'));
      body.appendChild(box);
      return;
    }
    const actions = h('div', { class: 'empty__actions' });
    if (state && state.can_build !== false) {
      actions.appendChild(h('button', {
        class: 'btn btn--primary', type: 'button', onclick: () => build(),
      }, icon('sparkles', { size: 14 }), h('span', {}, 'Построить')));
    }
    const importBtn = h('button', {
      class: 'btn btn--secondary', type: 'button', onclick: () => importFile(),
    }, icon('paperclip', { size: 14 }), h('span', {}, 'Превратить файл в отчёт'));
    actions.appendChild(importBtn);
    actions.appendChild(h('button', {
      class: 'btn btn--ghost', type: 'button', onclick: () => load(true),
    }, h('span', {}, 'Обновить')));
    box.appendChild(actions);
    box.appendChild(h('p', { class: 'small muted' },
      '«Построить» собирает отчёт из того, что уже есть в задаче: картина, ТЗ, '
      + 'решения, ход работы, файлы. Модели не вызываются.'));
    body.appendChild(box);
  }

  /**
   * Пустой отчёт старого образца (`report_empty`): объяснение и «Построить».
   * Не ошибка и точно не «задача не найдена» — причина называется словами.
   */
  function renderEmptyReport(err) {
    const reason = (err && err.details && err.details.reason)
      || (err && err.message) || 'в отчёте ноль блоков';
    setHeader('Отчёт пуст — 0 блоков', String(reason));
    body.textContent = '';
    body.removeAttribute('aria-busy');
    showImportAction('Дополнить файлом');
    const box = h('div', { class: 'rp-embed__empty' });
    box.appendChild(h('p', { class: 'rp-embed__explain' },
      'Отчёт собран, но в нём ноль блоков: заголовок есть, данных нет. '
      + 'Так бывает, когда команда ещё не собрала итог.'));
    box.appendChild(h('p', { class: 'small muted' }, String(reason)));
    box.appendChild(h('div', { class: 'empty__actions' },
      h('button', { class: 'btn btn--primary', type: 'button', onclick: () => build() },
        icon('sparkles', { size: 14 }), h('span', {}, 'Построить из данных задачи')),
      h('button', { class: 'btn btn--ghost', type: 'button', onclick: () => load(true) },
        h('span', {}, 'Обновить'))));
    body.appendChild(box);
    const where = (err && err.details && err.details.path) ? String(err.details.path) : '';
    if (where) body.appendChild(h('p', { class: 'rp-embed__reason small muted' }, `Файл отчёта: ${where}`));
  }

  function showError(err) {
    body.textContent = '';
    body.removeAttribute('aria-busy');
    bannerSlot.textContent = '';
    hideImportAction();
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
      apply();
    } catch (err) {
      CACHE.delete(rid);
      showError(err);
    } finally {
      loading = false;
    }
  }

  function apply() {
    const state = String((payload && payload.state) || '');
    if (state === 'ready') {
      renderReady(payload.report).catch((err) => showError(err));
    } else if (state === 'none') {
      renderNone(payload);
    } else if (state === 'building') {
      body.textContent = '';
      body.setAttribute('aria-busy', 'true');
      setHeader('Отчёт собирается', 'Можно вернуться через минуту');
      body.appendChild(skeleton(3));
      bannerSlot.textContent = '';
      hideImportAction();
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
      renderNone(payload || {}, true);
    }
  }

  /** «Построить»: сервер собирает отчёт из данных задачи (модели не вызываются). */
  async function build() {
    body.textContent = '';
    body.setAttribute('aria-busy', 'true');
    body.appendChild(skeleton(3));
    bannerSlot.textContent = '';
    try {
      const res = await api.post(`/api/requests/${encodeURIComponent(rid)}/actions`,
        { action: 'report_build' });
      const report = res && res.report ? res.report : null;
      if (!report) throw new Error('Сервер не вернул отчёт после сборки');
      payload = { state: 'ready', can_build: true, report, source: report.source || 'built' };
      CACHE.set(rid, { at: Date.now(), payload });
      await renderReady(report);
      toast(res && res.already
        ? 'У задачи уже есть отчёт команды — показан он'
        : 'Отчёт построен из данных задачи', 'ok');
    } catch (err) {
      showError(err);
    }
  }

  /**
   * Импорт не удался. W33 P2-2: если отчёт уже был построен, он остаётся на месте —
   * сбой чтения файла не имеет права стереть готовый отчёт, только назвать причину.
   */
  function importFail(err, keep) {
    if (!keep) {
      showError(err);
      return;
    }
    payload = keep;
    renderReady(keep.report).then(() => {
      const t = errorText(err);
      bannerSlot.appendChild(h('div', {
        class: 'banner banner--warn rp-embed__banner', role: 'status',
      }, icon('warning', { size: 14 }),
      h('div', { class: 'banner__text' },
        `Файл не превращён в отчёт: ${t.message}. Прежний отчёт оставлен как был.`)));
    }).catch(() => showError(err));
  }

  /** «Превратить файл в отчёт»: выбор Markdown и сборка вкладок без модели. */
  async function importFile() {
    // Уже построенный отчёт запоминаем ДО любых чисток экрана.
    const keep = payload && payload.state === 'ready' ? payload : null;
    let path = '';
    try {
      const picked = await api.post('/api/files/pick', { title: 'Файл Markdown для отчёта' });
      const paths = Array.isArray(picked && picked.paths) ? picked.paths : [];
      path = paths.length ? String(paths[0]) : '';
      if (!path) return;                      // человек закрыл окно — это не ошибка
    } catch (err) {
      importFail(err, keep);
      return;
    }
    hideImportAction();
    body.textContent = '';
    body.setAttribute('aria-busy', 'true');
    body.appendChild(skeleton(3));
    bannerSlot.textContent = '';
    try {
      const res = await api.post(`/api/requests/${encodeURIComponent(rid)}/actions`,
        { action: 'report_import', path });
      if (!res || !res.report) throw new Error('Сервер не вернул отчёт из файла');
      payload = { state: 'ready', can_build: true, report: res.report, source: 'import' };
      CACHE.set(rid, { at: Date.now(), payload });
      await renderReady(res.report);
      toast('Файл превращён в отчёт', 'ok');
    } catch (err) {
      importFail(err, keep);
    }
  }

  load();
  return section;
}

export default renderReportEmbed;
