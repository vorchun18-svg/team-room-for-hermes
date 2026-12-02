/**
 * svod-discuss.js — обсуждение ВНУТРИ свода (волна 33, пакет C2; Д68, Д56, Д42).
 *
 * Зачем: отдельной кнопки «Доработать» больше нет. Внизу свода стоит обычное
 * поле: текст, диктовка (общий `dictation-auto`, своих кнопок микрофона не
 * заводим), вложения (общий `attach-picker`). «Отправить» — это и есть
 * доработка: уходит одно действие `svod_feedback` (контракт K3), руководитель
 * читает замечание и отвечает новой версией свода.
 *
 * Замечание можно привязать к месту: клик по блоку картины (`svod-picture.js`)
 * вызывает `setAnchor` — над полем появляется чип «к блоку «Склад»» с ✕.
 *
 * «Ничего не теряется»: набранный текст и выбранный якорь живут в памяти
 * страницы (перерисовка опроса их не стирает), а поле помечено `data-draft-key`,
 * поэтому общий механизм черновиков (`drafts.js`) вернёт текст и после
 * перезагрузки. Пустой текст без вложений не отправляем: подсказка и фокус.
 *
 * Публично: createDiscuss, DISCUSS_CSS
 */

import { h } from '../util.js';
import { icon } from '../icons.js';
import { ensureCss } from '../ui.js';
import { enhanceAll } from '../dictation-auto.js';
import { createAttachPicker } from '../attach-picker.js';
import { anchorWord } from './svod-picture.js';

export const DISCUSS_CSS = 'css/svod-picture.css';
try { ensureCss(DISCUSS_CSS); } catch { /* страница без CSS — не беда */ }

/** Черновики в памяти страницы: перерисовка не стирает набранное. */
const DRAFTS = new Map();

function txt(value, max = 400) {
  const one = String(value === null || value === undefined ? '' : value).replace(/\s+/g, ' ').trim();
  return one.length > max ? one.slice(0, max - 1).trimEnd() + '…' : one;
}

/** Время «14:05» (без даты: замечания свежие, дата — в подсказке). */
function clock(at) {
  const n = Number(at) || 0;
  if (!n) return '';
  try {
    return new Date(n * 1000).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
  } catch {
    return '';
  }
}

/** Полная дата для подсказки. */
function stamp(at) {
  const n = Number(at) || 0;
  if (!n) return '';
  try { return new Date(n * 1000).toLocaleString('ru-RU'); } catch { return ''; }
}

/** Подписи состояния замечания (K3: sent|answered). */
const ITEM_RU = {
  sent: 'отправлено',
  answered: 'учтено',
};

/**
 * Поле обсуждения свода.
 * @param {{ctx: object, rid: string, detail: object, refresh?: Function,
 *          onChange?: (anchor: object|null) => void}} opts
 * @returns {{element: HTMLElement, update: (detail: object) => void,
 *            setAnchor: (anchor: object|null) => void, focus: () => void,
 *            getAnchor: () => object|null}}
 */
export function createDiscuss(opts = {}) {
  const o = opts || {};
  const ctx = o.ctx || {};
  const rid = String(o.rid || '');
  const api = ctx.api || null;
  const toast = typeof ctx.toast === 'function' ? ctx.toast : () => {};
  const refresh = typeof o.refresh === 'function' ? o.refresh : null;
  const onChange = typeof o.onChange === 'function' ? o.onChange : () => {};
  let detail = o.detail || {};
  let anchor = null;

  const storeKey = 'svod:' + rid;
  const saved = DRAFTS.get(storeKey) || { text: '', anchor: null };

  const fieldId = 'svod-discuss-' + rid.replace(/[^A-Za-z0-9_-]/g, '');

  /** Черновик переживает перезагрузку страницы (та же вкладка): «ничего не теряется». */
  const STORE_KEY = 'svod-draft:' + rid;
  const loadStored = () => { try { return String(sessionStorage.getItem(STORE_KEY) || ''); } catch { return ''; } };
  const saveStored = (v) => {
    try {
      if (String(v || '').trim()) sessionStorage.setItem(STORE_KEY, String(v));
      else sessionStorage.removeItem(STORE_KEY);
    } catch { /* приватный режим — поле всё равно работает */ }
  };

  const ta = h('textarea', {
    class: 'textarea svod-disc__text', id: fieldId, rows: 2,
    'data-draft-key': 'svod-discuss',
    placeholder: 'Идеи и доработки по результату — здесь: что поправить в картине',
    'aria-label': 'Замечание к своду — это и есть доработка',
    // Волна 34 (Д79): роль поля — идеи и доработки по результату. Общий helper
    // поля (D1) читает эту подпись; она же видна под полем.
    'data-field-hint': 'Свод — для идей и доработок по результату; замечание запускает новую версию.',
  });
  ta.value = String(saved.text || loadStored() || '');
  if (saved.anchor && typeof saved.anchor === 'object') anchor = saved.anchor;

  const picker = api && typeof api.post === 'function'
    ? createAttachPicker({
      api, toast, prefix: 'svod-attach', title: 'Материал к замечанию',
      label: 'Приложить', buttonClass: 'btn btn--ghost btn--sm', rowOnAdd: false,
    })
    : null;

  const labels = () => {
    const p = pictureOfLabels(detail);
    return p;
  };

  const anchorChip = h('span', { class: 'svod-disc__anchor', hidden: true });
  const anchorText = h('span', { class: 'svod-disc__anchor-t' });
  const anchorOff = h('button', {
    type: 'button', class: 'svod-disc__anchor-x', 'aria-label': 'Убрать привязку к месту',
    title: 'Убрать привязку',
  }, icon('close', { size: 11 }));
  anchorOff.addEventListener('click', () => setAnchor(null));
  anchorChip.append(icon('target', { size: 12 }), anchorText, anchorOff);

  const errLine = h('div', { class: 'svod-disc__err small', role: 'alert', hidden: true });
  const sendBtn = h('button', {
    type: 'button', class: 'btn btn--primary svod-disc__send', 'data-action': 'svod-feedback',
    title: 'Руководитель получит замечание и ответит новой версией свода',
  }, icon('send', { size: 13 }), 'Отправить замечание');

  const mineCap = h('span', { class: 'svod-disc__mine-cap' });
  const mineList = h('ul', { class: 'svod-disc__mine-list' });
  const mine = h('details', { class: 'svod-disc__mine' });
  mine.append(h('summary', { class: 'svod-disc__mine-sum' },
    icon('comment-discussion', { size: 12 }), mineCap), mineList);

  const openChip = h('span', { class: 'chip chip--info svod-disc__wait', hidden: true },
    'ждёт руководителя');

  const cap = h('div', { class: 'svod-disc__cap' },
    h('span', { class: 'svod-disc__cap-t' }, icon('comment-draft', { size: 13 }),
      'Ваше замечание = доработка'),
    openChip);

  const hint = h('span', { class: 'svod-disc__hint small muted' },
    'Свод — для идей и доработок по результату · Ctrl+Enter — отправить');

  const row = h('div', { class: 'svod-disc__row' },
    picker ? picker.button : null,
    picker ? picker.chipsHost : null,
    hint,
    h('div', { class: 'spacer' }),
    sendBtn);

  const element = h('div', { class: 'svod-disc', 'data-svod-discuss': rid },
    cap, anchorChip, ta, row, errLine, mine);
  if (picker && picker.row) element.appendChild(picker.row);

  /** Подписи блоков текущей картины (для чипа якоря). */
  function pictureOfLabels(d) {
    const pic = d && d.picture && typeof d.picture === 'object' ? d.picture : null;
    const lb = pic && pic.labels && typeof pic.labels === 'object' ? pic.labels : {};
    return { block: txt(lb.block || 'блок', 24) };
  }

  /** Показать (или снять) чип привязки и запомнить выбор. */
  function setAnchor(next) {
    anchor = next && typeof next === 'object' && (next.id || next.title)
      ? { kind: String(next.kind || 'block'), id: String(next.id || ''), title: txt(next.title, 120) }
      : null;
    if (anchor) {
      anchorText.textContent = anchorWord(anchor.kind, anchor.title, labels());
      anchorChip.removeAttribute('hidden');
    } else {
      anchorChip.setAttribute('hidden', '');
    }
    const cur = DRAFTS.get(storeKey) || { text: '', anchor: null };
    DRAFTS.set(storeKey, { text: cur.text, anchor });
    onChange(anchor);
  }

  /** Список «Ваши замечания»: отправлено / учтено в vN (K3). */
  function paintMine() {
    const box = detail && detail.svod_feedback && typeof detail.svod_feedback === 'object'
      ? detail.svod_feedback : {};
    const items = Array.isArray(box.items) ? box.items.filter((x) => x && txt(x.text, 400)) : [];
    const waiting = Boolean(box.open);
    openChip.hidden = !waiting;
    if (!items.length) {
      mineCap.textContent = 'Ваших замечаний пока нет';
      mineList.replaceChildren();
      mine.setAttribute('hidden', '');
      return;
    }
    mine.removeAttribute('hidden');
    const sent = items.filter((x) => String(x.status) === 'sent').length;
    mineCap.textContent = waiting
      ? 'Ваши замечания · ' + (sent ? sent + ' ждёт ответа' : 'в работе')
      : 'Ваши замечания · ' + items.length;
    mineList.replaceChildren(...items.slice(0, 6).map((item) => {
      const done = String(item.status) === 'answered';
      const where = done && Number(item.answered_in)
        ? 'учтено в v' + Number(item.answered_in)
        : (ITEM_RU[item.status] || 'отправлено');
      return h('li', {
        class: 'svod-disc__mine-item', 'data-status': String(item.status || 'sent'),
        title: stamp(item.at) + (item.anchor && item.anchor.title
          ? ' · ' + anchorWord(item.anchor.kind, item.anchor.title, labels()) : ''),
      },
      h('span', { class: 'svod-disc__mine-text' }, txt(item.text, 160)),
      h('span', { class: 'chip chip--' + (done ? 'ok' : 'muted') + ' svod-disc__mine-state' }, where));
    }));
    if (items.length > 6) {
      mineList.appendChild(h('li', { class: 'svod-disc__mine-more small muted' },
        'ещё ' + (items.length - 6)));
    }
  }

  /** Запомнить набранное (перерисовка страницы текст не стирает). */
  function remember() {
    const cur = DRAFTS.get(storeKey) || { text: '', anchor };
    DRAFTS.set(storeKey, { text: String(ta.value || ''), anchor: cur.anchor || anchor });
    saveStored(ta.value);
  }
  ta.addEventListener('input', remember);

  /** Показать ошибку рядом с полем и тостом — не молча. */
  function fail(message) {
    const text = String(message || '').trim() || 'Замечание не отправлено — попробуйте ещё раз';
    errLine.textContent = text;
    errLine.hidden = false;
    toast(text, 'danger');
  }

  let busy = false;

  /** «Отправить» = доработка: одно действие `svod_feedback` с якорем. */
  async function submit() {
    if (busy || !sendBtn) return;
    const text = String(ta.value || '').trim();
    const files = picker ? picker.goodPaths() : [];
    if (!text && !files.length) {
      errLine.textContent = 'Напишите замечание или приложите файл — пустое сообщение не отправить.';
      errLine.hidden = false;
      try { ta.focus({ preventScroll: true }); } catch { /* старый браузер */ }
      return;
    }
    if (!api || typeof api.post !== 'function') {
      fail('Нет связи с приложением — замечание не отправлено');
      return;
    }
    busy = true;
    sendBtn.disabled = true;
    sendBtn.classList.add('is-busy');
    errLine.hidden = true;
    const body = { action: 'svod_feedback', text, intent: 'feedback' };
    if (files.length) body.attachments = files;
    if (anchor) body.anchor = anchor;
    try {
      const res = await api.post('/api/requests/' + encodeURIComponent(rid) + '/actions', body);
      toast((res && res.message) || 'Замечание отправлено руководителю — ответ придёт новой версией свода', 'ok');
      ta.value = '';
      DRAFTS.delete(storeKey);
      saveStored('');
      if (picker && typeof picker.clear === 'function') picker.clear();
      setAnchor(null);
      if (refresh) await refresh({ force: true });
    } catch (err) {
      fail((err && err.message) || '');
    } finally {
      busy = false;
      sendBtn.disabled = false;
      sendBtn.classList.remove('is-busy');
    }
  }
  sendBtn.addEventListener('click', submit);
  ta.addEventListener('keydown', (ev) => {
    if (ev && ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) {
      if (typeof ev.preventDefault === 'function') ev.preventDefault();
      submit();
    }
  });

  try { enhanceAll(element); } catch (err) { console.warn('[svod] микрофон в поле замечания:', err); }

  paintMine();
  if (anchor) setAnchor(anchor); else anchorChip.setAttribute('hidden', '');

  return {
    element,
    getAnchor: () => anchor,
    setAnchor,
    /** Фокус в поле (кнопка шапки, клик по блоку, плашка «отстаёт»). */
    focus() {
      try {
        if (typeof element.scrollIntoView === 'function') {
          element.scrollIntoView({ block: 'center', behavior: 'smooth' });
        }
        if (typeof ta.focus === 'function') ta.focus({ preventScroll: true });
      } catch { /* старый браузер */ }
    },
    /** Обновление по данным: поле, ввод и якорь не трогаем никогда. */
    update(nextDetail) {
      detail = nextDetail || detail;
      paintMine();
      if (anchor) anchorText.textContent = anchorWord(anchor.kind, anchor.title, labels());
    },
  };
}

export default { createDiscuss, DISCUSS_CSS };
