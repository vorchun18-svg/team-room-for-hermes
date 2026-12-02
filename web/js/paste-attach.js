/**
 * paste-attach.js — вставка картинок и файлов из буфера и перетаскивание (W34-D2, Д82).
 *
 * Что делает
 * ----------
 *  • Ctrl+V в поле: картинки и файлы из `clipboardData` уходят на сервер
 *    (`POST /api/attachments/paste`, K4) и появляются чипами в общем списке
 *    вложений (`attach-picker.js`) — с миниатюрой и «Убрать».
 *  • Текст вставляется как обычно. Если в буфере и текст, и картинка — происходит
 *    И то, И другое: текст не подменяем и не теряем.
 *  • Перетаскивание файлов на поле: подсветка «Отпустите файлы», затем те же чипы.
 *  • Ошибка всегда называется человеческим текстом (размер, тип, секрет) и не
 *    стирает уже прикреплённое.
 *
 * Контракт с общим полем (K5)
 * ---------------------------
 * Публичная функция — `installPasteAttach(field, ctl)`. Её вызовет общий helper
 * поля (D1), когда сдаст; до этого `startPasteAuto()` сам находит поля со
 * скрепкой (кнопка с `data-attach-picker`) и ставит обработчик туда.
 *
 * `ctl`: `{api, picker, room, rid, toast, onChange, statusHost}` — всё
 * необязательное, кроме `api` и `picker` для фактической загрузки.
 *
 * Физический буфер Windows автоматикой не проверить: тесты имитируют
 * `ClipboardEvent`/`DataTransfer` (см. `tests/w34d2-paste.test.mjs`).
 */

import { h } from './util.js';
import { icon } from './icons.js';
import { ensureCss } from './ui.js';
import { pickerOf } from './attach-picker.js';

/** Предел содержимого — как на сервере. */
export const MAX_BYTES = 20 * 1024 * 1024;

/** Типы, которые сервер принимает как картинку (по первым байтам). */
export const IMAGE_MIME = /^image\/(png|jpe?g|gif|webp|bmp)$/i;

const INSTALLED = new WeakMap();
/** Все живые обработчики: по ним ищем уже поставленный на предке/потомке. */
const LIVE = new Set();
/** События, уже обработанные вставкой: один Ctrl+V — ровно одна загрузка. */
const SEEN = new WeakSet();
/** Кнопки, для которых поле не нашли (чтобы не искать каждый раз). */
const SKIPPED = new WeakSet();

/** Один автоустановщик на страницу (MutationObserver не плодим). */
const AUTO = { started: false, stop: null };

/** Это само поле ввода (а не оболочка)? */
function isFieldNode(node) {
  if (!node || node.nodeType !== 1) return false;
  const tag = String(node.tagName || '').toLowerCase();
  if (tag === 'textarea' || tag === 'input') return true;
  return Boolean(node.getAttribute && node.getAttribute('contenteditable') === 'true');
}

/**
 * Поле внутри узла. Оболочка с ОДНИМ полем → само поле: обработчик ставится
 * на конкретное поле, а не на общий контейнер (иначе вставка в соседнее поле
 * уходит в чужую скрепку и даёт лишние POST).
 * @param {HTMLElement} node
 * @returns {HTMLElement|null}
 */
export function fieldInside(node) {
  if (!node || node.nodeType !== 1) return null;
  if (isFieldNode(node)) return node;
  let list = [];
  if (typeof node.querySelectorAll === 'function') {
    try { list = Array.from(node.querySelectorAll('textarea, input, [contenteditable="true"]')); } catch { list = []; }
  }
  if (!list.length) {
    // Мини-DOM и старые движки: обходим детей сами.
    const walk = (n) => {
      for (const child of n.childNodes || []) {
        if (!child || child.nodeType !== 1) continue;
        if (isFieldNode(child)) list.push(child);
        walk(child);
      }
    };
    walk(node);
  }
  // Поле пути самого компонента вложений — не цель вставки.
  const clean = list.filter((el) => !(el.closest && el.closest('.attach-row')));
  return clean.length === 1 ? clean[0] : null;
}

/** `host` содержит `node` (или совпадает). */
function holds(host, node) {
  if (!host || !node) return false;
  if (host === node) return true;
  if (typeof host.contains === 'function') {
    try { return Boolean(host.contains(node)); } catch { /* мини-DOM без contains */ }
  }
  let n = node;
  for (let i = 0; n && i < 400; i += 1) {
    if (n === host) return true;
    n = n.parentNode || null;
  }
  return false;
}

/**
 * Живой обработчик, который уже накрывает этот узел: стоит на самом узле, на
 * его предке (общая оболочка) или на вложенном поле. Второй обработчик в той
 * же ветке события не ставим — иначе одна вставка даёт несколько POST.
 */
function relatedHandle(node) {
  for (const h of LIVE) {
    if (!h || h.dead) continue;
    if (holds(node, h.field) || holds(h.field, node) || holds(node, h.host)) return h;
  }
  return null;
}

/** Байты → base64 без переполнения стека на больших файлах. */
export function bytesToBase64(bytes) {
  const view = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes || []);
  let out = '';
  const chunk = 0x8000;
  for (let i = 0; i < view.length; i += chunk) {
    out += String.fromCharCode.apply(null, view.subarray(i, i + chunk));
  }
  return typeof btoa === 'function' ? btoa(out) : Buffer.from(out, 'binary').toString('base64');
}

/** Содержимое файла в base64 (ArrayBuffer, иначе FileReader). */
export async function fileToBase64(file) {
  if (!file) throw new Error('Вставка пустая — попробуйте ещё раз.');
  if (typeof file.arrayBuffer === 'function') {
    return bytesToBase64(new Uint8Array(await file.arrayBuffer()));
  }
  if (typeof FileReader === 'function') {
    return await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const text = String(reader.result || '');
        const comma = text.indexOf(',');
        resolve(comma >= 0 ? text.slice(comma + 1) : text);
      };
      reader.onerror = () => reject(new Error('Не удалось прочитать вставленное — повторите.'));
      reader.readAsDataURL(file);
    });
  }
  throw new Error('Браузер не умеет прочитать вставленный файл.');
}

/** Имя из файла буфера: у картинки без имени — «скриншот». */
export function fileLabel(file, index = 0) {
  const name = String((file && file.name) || '').trim();
  if (name && !/^(image|blob)(\.\w+)?$/i.test(name)) return name;
  const ext = IMAGE_MIME.test(String((file && file.type) || '')) ? '.png' : '';
  return 'скриншот' + (index ? '-' + (index + 1) : '') + ext;
}

/**
 * Файлы из `clipboardData`: `items` (kind=file) и запасной `files`.
 * Возвращает массив `{file, name, mime, size}` без повторов.
 */
export function clipboardFiles(data) {
  if (!data) return { files: [], text: false };
  const out = [];
  const seen = new Set();
  const push = (file, index) => {
    if (!file) return;
    const key = [file.name || '', file.size || 0, file.type || '', index].join('|');
    if (seen.has(key)) return;
    seen.add(key);
    out.push({ file, name: fileLabel(file, out.length), mime: String(file.type || ''), size: Number(file.size) || 0 });
  };
  const items = data.items ? Array.from(data.items) : [];
  items.forEach((item, index) => {
    if (!item || item.kind !== 'file' || typeof item.getAsFile !== 'function') return;
    push(item.getAsFile(), index);
  });
  if (!out.length && data.files) Array.from(data.files).forEach((file, index) => push(file, index));
  let text = false;
  try {
    text = Boolean(String(data.getData ? data.getData('text/plain') || '' : '').trim());
  } catch { text = false; }
  return { files: out, text };
}

/** Файлы из `DataTransfer` (перетаскивание). */
export function droppedFiles(dataTransfer) {
  if (!dataTransfer) return [];
  const out = [];
  const seen = new Set();
  const list = dataTransfer.files ? Array.from(dataTransfer.files) : [];
  list.forEach((file) => {
    if (!file) return;
    const key = [file.name || '', file.size || 0, file.type || ''].join('|');
    if (seen.has(key)) return;
    seen.add(key);
    out.push({ file, name: fileLabel(file, out.length), mime: String(file.type || ''), size: Number(file.size) || 0 });
  });
  return out;
}

/** Комната и задача из адреса: `#/room/<комната>/request/<rid>`. */
export function contextFromHash(hash) {
  const raw = String(hash == null ? (typeof location !== 'undefined' ? location.hash : '') : hash);
  const parts = raw.replace(/^#/, '').split('/').filter(Boolean);
  if (parts[0] !== 'room' || !parts[1]) return { room: '', rid: '' };
  let room = parts[1];
  let rid = '';
  try { room = decodeURIComponent(room); } catch { /* как есть */ }
  if (parts[2] === 'request' && parts[3]) {
    try { rid = decodeURIComponent(parts[3]); } catch { rid = parts[3]; }
  }
  return { room, rid };
}

function sizeText(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return n + ' Б';
  if (n < 1024 * 1024) return Math.round(n / 1024) + ' КБ';
  return (Math.round(n / (1024 * 1024) * 10) / 10).toString().replace('.', ',') + ' МБ';
}

/**
 * Поставить вставку и перетаскивание на поле.
 *
 * @param {HTMLElement} field — поле или его обёртка (слушатели — на обёртке).
 * @param {object} ctl — `{api, picker, room, rid, toast, onChange, statusHost}`.
 * @returns {{paste:Function, drop:Function, uploadFiles:Function, destroy:Function,
 *            isBusy:Function, statusEl:HTMLElement}}
 */
export function installPasteAttach(field, ctl = {}) {
  if (!field) return null;
  // Обработчик — на КОНКРЕТНОЕ поле, а не на общую оболочку: иначе вставка в
  // соседнее поле попадает в чужую скрепку (и один Ctrl+V даёт несколько POST).
  const target = fieldInside(field) || field;
  const already = INSTALLED.get(target) || relatedHandle(target);
  if (already && !already.dead) {
    // Повторная установка не плодит обработчики, а дополняет контекст: поле,
    // впервые оборудованное автоподстановкой БЕЗ api, позже получает api и
    // скрепку — вставка начинает работать, а не остаётся «нет связи».
    upgrade(already, ctl);
    if (!INSTALLED.has(target)) INSTALLED.set(target, already);
    return already;
  }
  ensureCss('css/paste-attach.css');

  const o = ctl || {};
  const ctx = {
    api: o.api || (o.picker && o.picker.api) || null,
    picker: o.picker || null,
    room: o.room || '', rid: o.rid || '',
    toast: typeof o.toast === 'function' ? o.toast
      : (o.picker && typeof o.picker.toast === 'function' ? o.picker.toast : () => {}),
    onChange: typeof o.onChange === 'function' ? o.onChange : null,
    statusHost: o.statusHost || null,
  };
  // Место для подсветки/строки состояния/чипов: оболочка поля, но НЕ само поле
  // (в textarea нельзя вкладывать узлы).
  const hostEl = (o.el && o.el.nodeType === 1 && o.el !== target)
    ? o.el : (target.parentElement || target);
  const state = { busy: false, active: 0, dragDepth: 0 };

  const statusEl = h('div', { class: 'paste-attach__status small', role: 'status', hidden: true });
  const dropEl = h('div', { class: 'paste-attach__drop', hidden: true },
    icon('attach', { size: 16 }), h('span', null, 'Отпустите файлы — они прикрепятся'));
  try {
    hostEl.classList.add('paste-attach-host');
    (ctx.statusHost || hostEl).appendChild(statusEl);
    hostEl.appendChild(dropEl);
    target.setAttribute('data-paste-attach', '1');
    target.setAttribute('data-attach-mode', 'paste');
  } catch { /* поле без DOM — тесты зовут обработчики напрямую */ }

  let hideTimer = 0;
  function toggle(node, on) {
    node.hidden = !on;
    try {
      if (on) node.removeAttribute('hidden');
      else node.setAttribute('hidden', '');
    } catch { /* без DOM */ }
  }
  function say(text, kind = 'info', ms = 6000) {
    if (!text) { toggle(statusEl, false); statusEl.textContent = ''; return; }
    statusEl.textContent = String(text);
    statusEl.dataset.kind = kind;
    toggle(statusEl, true);
    if (hideTimer) clearTimeout(hideTimer);
    if (ms > 0) hideTimer = setTimeout(() => { toggle(statusEl, false); statusEl.textContent = ''; }, ms);
  }

  function setBusy(on, label) {
    state.busy = Boolean(on);
    toggle(dropEl, false);
    if (on) say(label || 'Прикрепляю вставленное…', 'work', 0);
    else if (statusEl.dataset.kind === 'work') say('', 'info', 0);
  }

  function roomContext() {
    const fromHash = contextFromHash();
    return {
      room: String(ctx.room || fromHash.room || ''),
      rid: String(ctx.rid || fromHash.rid || ''),
    };
  }

  /**
   * Приложение для загрузки. Если поле оборудовано раньше, чем вьюха передала
   * `api` (автоподстановка D1), берём общий клиент приложения: он один на
   * страницу и всегда говорит с тем же сервером.
   */
  async function apiClient() {
    if (ctx.api && typeof ctx.api.post === 'function') return ctx.api;
    try {
      const mod = await import('./api.js');
      if (mod && mod.api && typeof mod.api.post === 'function') {
        ctx.api = mod.api;
        return ctx.api;
      }
    } catch { /* модуль клиента не загрузился — скажем «нет связи» ниже */ }
    return ctx.api || null;
  }

  /**
   * Куда положить чипы, если у поля нет своей скрепки: свой список вложений
   * (тот же `attach-picker.js`, только без кнопки). Новых кнопок не рисуем —
   * вставка работает и в поле без скрепки (ответ на вопрос, комментарий).
   */
  async function pickerLazy() {
    if (ctx.picker) return ctx.picker;
    try {
      const mod = await import('./attach-picker.js');
      if (!mod || typeof mod.createAttachPicker !== 'function') return null;
      const p = mod.createAttachPicker({
        api: ctx.api, toast: ctx.toast, prefix: 'paste-attach', chipsOnly: true,
      });
      ctx.picker = p;
      try {
        const anchor = (ctx.statusHost && ctx.statusHost.nodeType === 1) ? ctx.statusHost : hostEl;
        if (anchor && anchor.parentNode && typeof anchor.parentNode.insertBefore === 'function') {
          anchor.parentNode.insertBefore(p.chipsHost, anchor.nextSibling);
        } else if (anchor && typeof anchor.appendChild === 'function') {
          anchor.appendChild(p.chipsHost);
        }
      } catch { /* чипы появятся при следующей вставке */ }
      return p;
    } catch { return null; }
  }

  /** Загрузить список файлов и добавить их чипами в общий список вложений. */
  async function uploadFiles(entries) {
    if (state.dead) return [];
    const list = Array.isArray(entries) ? entries.filter(Boolean) : [];
    if (!list.length) return [];
    const api = await apiClient();
    if (!api || typeof api.post !== 'function') {
      say('Нет связи с приложением — вставленное не сохранено. Повторите, когда связь вернётся.', 'error', 12000);
      ctx.toast('Нет связи с приложением — вставленное не сохранено', 'danger');
      return [];
    }
    const picker = await pickerLazy();
    if (!picker) {
      say('Это поле не принимает вложения — вставьте файл в поле со скрепкой.', 'error', 10000);
      return [];
    }
    const where = roomContext();
    if (!where.room) {
      say('Не понял, в какую комнату сохранить вставленное — откройте задачу в комнате и повторите.', 'error', 12000);
      return [];
    }
    const saved = [];
    state.active += 1;
    setBusy(true, list.length > 1 ? 'Прикрепляю ' + list.length + ' файла…' : 'Прикрепляю «' + list[0].name + '»…');
    for (const entry of list) {
      const name = entry.name || 'вставка';
      if (entry.size && entry.size > MAX_BYTES) {
        const text = '«' + name + '» больше 20 МБ (' + sizeText(entry.size) + ') — уменьшите картинку '
          + 'или прикрепите файл скрепкой.';
        say(text, 'error', 12000);
        ctx.toast(text, 'warn');
        continue;
      }
      try {
        const data_base64 = await fileToBase64(entry.file);
        const res = await api.post('/api/attachments/paste', {
          room: where.room, rid: where.rid, name, mime: entry.mime || '', data_base64,
        });
        if (!res || !res.path) throw new Error('Сервер не вернул путь вставленного — повторите.');
        const thumb = res.kind === 'image'
          ? '/api/attach/file?room=' + encodeURIComponent(where.room)
            + '&path=' + encodeURIComponent(res.path)
          : '';
        saved.push({ ...res, thumb });
      } catch (err) {
        const text = (err && err.message) ? err.message : 'Не удалось сохранить «' + name + '» — повторите.';
        say(text, 'error', 12000);
        ctx.toast(text, 'danger');
      }
    }
    if (saved.length) {
      picker.addUploaded(saved.map((item) => ({
        path: item.path, name: item.name, size: item.size, mime: item.mime,
        kind: item.kind, thumb: item.thumb, uploaded: true,
      })));
      say(saved.length > 1
        ? 'Прикреплено файлов: ' + saved.length
        : 'Прикреплено: ' + (saved[0].name || 'файл'), 'ok', 5000);
      if (typeof ctx.onChange === 'function') {
        try { ctx.onChange(picker.items ? picker.items() : saved, picker); } catch { /* необязательно */ }
      }
    }
    state.active = Math.max(0, state.active - 1);
    if (!state.active) setBusy(false);
    return saved;
  }

  /** Ctrl+V: картинки и файлы — на сервер; текст — обычной вставкой. */
  function paste(ev) {
    const data = ev && (ev.clipboardData || (typeof window !== 'undefined' ? window.clipboardData : null));
    if (!data) return false;
    const { files, text } = clipboardFiles(data);
    if (!files.length) return false;
    // Одно событие обрабатывается РОВНО ОДИН РАЗ, даже если в ветке события
    // оказалось несколько обработчиков (оболочка + поле, старая и новая сборка).
    if (SEEN.has(ev)) return false;
    SEEN.add(ev);
    // Только файлы — гасим вставку «пустого текста» и blob-URL. Текст+картинка:
    // текст вставляется как обычно, картинка уходит отдельно.
    if (!text) {
      try { ev.preventDefault(); } catch { /* синтетическое событие */ }
    }
    uploadFiles(files).catch(() => {});
    return true;
  }

  /** Перетаскивание файлов на поле. */
  function drop(ev) {
    const dt = ev && ev.dataTransfer;
    if (!dt) return false;
    const files = droppedFiles(dt);
    if (!files.length) return false;
    if (SEEN.has(ev)) return false;
    SEEN.add(ev);
    if (ev.preventDefault) ev.preventDefault();
    state.dragDepth = 0;
    toggle(dropEl, false);
    uploadFiles(files).catch(() => {});
    return true;
  }

  function dragEnter(ev) {
    const dt = ev && ev.dataTransfer;
    if (!dt) return;
    const types = dt.types ? Array.from(dt.types) : [];
    if (types.length && !types.includes('Files')) return;
    state.dragDepth += 1;
    if (ev.preventDefault) ev.preventDefault();
    if (dt.dropEffect !== undefined) dt.dropEffect = 'copy';
    toggle(dropEl, true);
  }

  function dragOver(ev) {
    const dt = ev && ev.dataTransfer;
    if (!dt) return;
    if (ev.preventDefault) ev.preventDefault();
    if (dt.dropEffect !== undefined) dt.dropEffect = 'copy';
  }

  function dragLeave() {
    state.dragDepth = Math.max(0, state.dragDepth - 1);
    if (!state.dragDepth) toggle(dropEl, false);
  }

  // Вставка слушает само поле (textarea); перетаскивание — оболочку, чтобы
  // подсветка накрывала поле целиком и работала и по краям рамки.
  const onField = { paste: (ev) => paste(ev) };
  const onHost = {
    drop: (ev) => drop(ev),
    dragenter: (ev) => dragEnter(ev),
    dragover: (ev) => dragOver(ev),
    dragleave: () => dragLeave(),
  };
  for (const [name, fn] of Object.entries(onField)) {
    try { target.addEventListener(name, fn); } catch { /* без DOM */ }
  }
  for (const [name, fn] of Object.entries(onHost)) {
    try { hostEl.addEventListener(name, fn); } catch { /* без DOM */ }
  }

  const handle = {
    field: target, host: hostEl, statusEl, dropEl, ctx,
    paste, drop, uploadFiles,
    isBusy: () => state.busy,
    upgrade: (next) => upgrade(handle, next),
    destroy() {
      if (handle.dead) return;
      handle.dead = true;
      state.dead = true;
      for (const [name, fn] of Object.entries(onField)) {
        try { target.removeEventListener(name, fn); } catch { /* без DOM */ }
      }
      for (const [name, fn] of Object.entries(onHost)) {
        try { hostEl.removeEventListener(name, fn); } catch { /* без DOM */ }
      }
      try { statusEl.remove(); dropEl.remove(); } catch { /* без DOM */ }
      try {
        target.removeAttribute('data-paste-attach');
        target.removeAttribute('data-attach-mode');
      } catch { /* без DOM */ }
      INSTALLED.delete(target);
      INSTALLED.delete(hostEl);
      LIVE.delete(handle);
      // Оболочка могла быть зарегистрирована раньше (старая установка на контейнер).
      for (const node of [target, hostEl]) {
        if (node && INSTALLED.get(node) === handle) INSTALLED.delete(node);
      }
    },
  };
  INSTALLED.set(target, handle);
  if (hostEl !== target) INSTALLED.set(hostEl, handle);
  LIVE.add(handle);
  return handle;
}

/**
 * Дополнить уже стоящий обработчик новым контекстом (api/скрепка/комната).
 * Обработчики при этом НЕ добавляются — сколько бы раз поле ни оборудовали,
 * вставка остаётся одна.
 */
function upgrade(handle, ctl) {
  const o = ctl || {};
  const c = handle && handle.ctx;
  if (!c) return handle;
  const api = o.api || (o.picker && o.picker.api) || null;
  if (api && typeof api.post === 'function') c.api = api;
  if (o.picker) c.picker = o.picker;
  if (o.room) c.room = String(o.room);
  if (o.rid) c.rid = String(o.rid);
  if (typeof o.toast === 'function') c.toast = o.toast;
  if (typeof o.onChange === 'function') c.onChange = o.onChange;
  return handle;
}

/**
 * Найти поля со скрепкой и поставить вставку.
 *
 * До сдачи D1 это единственная установка: скрепка (`attach-picker.js`) помечает
 * кнопку `data-attach-picker`, по ней и находим поле и компонент вложений.
 * Когда D1 сдаст общий helper, он вызовет `installPasteAttach` сам.
 */
export function installAllFields(root, extra = {}) {
  const doc = root && root.querySelectorAll ? root : (typeof document !== 'undefined' ? document : null);
  if (!doc) return 0;
  let count = 0;
  const buttons = doc.querySelectorAll('button[data-attach-picker]');
  for (const button of Array.from(buttons)) {
    if (SKIPPED.has(button)) continue;
    const picker = pickerOf(button);
    let host = button.parentElement;
    let field = null;
    for (let depth = 0; host && depth < 8; depth += 1, host = host.parentElement) {
      const area = host.querySelector ? host.querySelector('textarea, [contenteditable="true"]') : null;
      if (area && !area.closest('.attach-row')) { field = host; break; }
    }
    if (!field) { SKIPPED.add(button); continue; }
    // Ставим на КОНКРЕТНОЕ поле, а не на общий контейнер: иначе одна скрепка
    // «накрывает» соседние поля и вставка в них уходит в чужой список вложений.
    const handle = installPasteAttach(field, {
      ...extra, picker, el: (field.closest && field.closest('.mic-field')) || null,
    });
    SKIPPED.add(button);
    if (handle) count += 1;
  }
  return count;
}

/**
 * Следить за страницей и ставить вставку на новые поля со скрепкой
 * (страница задачи перерисовывается опросом; новые поля появляются позже).
 */
export function startPasteAuto(root, extra = {}) {
  const scope = root || (typeof document !== 'undefined' ? document.body : null);
  if (!scope) return () => {};
  if (AUTO.started) { installAllFields(scope, extra); return AUTO.stop; }
  AUTO.started = true;
  const run = () => { try { installAllFields(scope, extra); } catch { /* необязательно */ } };
  run();
  if (typeof MutationObserver !== 'function') { AUTO.stop = run; return run; }
  let timer = 0;
  const observer = new MutationObserver(() => {
    if (timer) return;
    timer = setTimeout(() => { timer = 0; run(); }, 120);
  });
  observer.observe(scope, { childList: true, subtree: true });
  AUTO.stop = () => {
    observer.disconnect();
    if (timer) clearTimeout(timer);
    AUTO.started = false;
  };
  return AUTO.stop;
}

export default installPasteAttach;
