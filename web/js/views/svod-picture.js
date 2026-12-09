/**
 * svod-picture.js — свод-картина: что получилось, схема блоков, действующие
 * решения и главные файлы кнопками (волна 33, пакет C2; дефекты Д65, Д69, Д71).
 *
 * Зачем: свод перестаёт быть журналом. Сверху — картина результата по
 * контракту K2 (`GET /api/requests/<id>` → поле `picture`): заголовок, краткое
 * «что получилось», компактная СТАТИЧНАЯ схема блоков, действующие решения
 * одной строкой, 1–3 главных файла кнопками (не путями). Подписи блоков —
 * из `picture.labels` и зависят от вида результата: у кода «блоки», у стратегии
 * «направления», у поиска «выводы», у документа «разделы», у рассылки «этапы».
 *
 * Клик по блоку не открывает окно: он выбирает якорь замечания и передаёт его
 * полю обсуждения (`svod-discuss.js`), которое ставит фокус в поле. Схема
 * рисуется без координат — раскладку карты считает сервер (K4), здесь только
 * компактный порядок блоков и стрелки соседних связей.
 *
 * Старая задача без `picture` (или `present: false`) — не ошибка: карточка
 * показывает прежний свод, а `buildPictureEmpty` даёт плашку
 * «Картины ещё нет · Собрать картину» (действие `picture_request`).
 *
 * Публично: buildPicture, buildPictureEmpty, pictureOf, anchorWord, PIC_CSS
 */

import { h } from '../util.js';
import { pointButton } from './message-point.js';
import { icon } from '../icons.js';
import { mdBlock, ensureCss } from '../ui.js';
import { openArtifactPath } from './request-parts.js';

export const PIC_CSS = 'css/svod-picture.css';
try { ensureCss(PIC_CSS); } catch { /* страница без CSS — не беда */ }

/** Подпись состояния блока (K2: done|partial|open). */
export const STATUS_RU = { done: 'готово', partial: 'частично', open: 'не решено' };

/** Тон чипа по состоянию блока. */
const STATUS_TONE = { done: 'ok', partial: 'warn', open: 'muted' };

/** Винительный падеж подписи блока — для чипа якоря «к блоку X». */
const TO_WORD = {
  'блок': 'блоку', 'направление': 'направлению', 'вывод': 'выводу',
  'раздел': 'разделу', 'этап': 'этапу', 'часть': 'части',
};

function txt(value, max = 400) {
  const one = String(value === null || value === undefined ? '' : value).replace(/\s+/g, ' ').trim();
  return one.length > max ? one.slice(0, max - 1).trimEnd() + '…' : one;
}

/**
 * Подпись якоря по-русски: «к блоку «Склад»», «к файлу «Схема»».
 * @param {string} kind block|paragraph|decision|file
 * @param {string} title
 * @param {{block?: string}} [labels]
 * @returns {string}
 */
export function anchorWord(kind, title, labels) {
  const t = txt(title, 80);
  const blockWord = txt((labels && labels.block) || 'блок', 24);
  if (kind === 'file') return 'к файлу «' + t + '»';
  if (kind === 'decision') return 'к решению «' + t + '»';
  if (kind === 'paragraph') return 'к абзацу «' + t + '»';
  return 'к ' + (TO_WORD[blockWord] || blockWord) + ' «' + t + '»';
}

/**
 * Нормализованная картина задачи. `null` — картины нет (старая задача).
 * Валидация мягкая: чего нет — то не рисуем, ничего не падает.
 * @param {object} detail карточка задачи
 * @returns {object|null}
 */
export function pictureOf(detail) {
  const raw = detail && detail.picture;
  if (!raw || typeof raw !== 'object' || raw.present !== true) return null;
  const labels = raw.labels && typeof raw.labels === 'object' ? raw.labels : {};
  const blocks = (Array.isArray(raw.blocks) ? raw.blocks : [])
    .filter((b) => b && typeof b === 'object' && (b.title || b.id))
    .map((b, i) => ({
      id: String(b.id || 'b' + (i + 1)),
      title: txt(b.title, 120) || 'Блок ' + (i + 1),
      text: txt(b.function, 300),
      status: ['done', 'partial', 'open'].includes(String(b.status)) ? String(b.status) : 'open',
      links: (Array.isArray(b.links) ? b.links : []).filter((l) => l && typeof l === 'object'),
    }));
  const decisions = (Array.isArray(raw.decisions) ? raw.decisions : [])
    .filter((x) => x && txt(x.text, 200))
    .map((x, i) => ({ id: String(x.id || 'd' + (i + 1)), text: txt(x.text, 200) }));
  const files = (Array.isArray(raw.key_files) ? raw.key_files : [])
    .filter((f) => f && typeof f === 'object' && (f.path || f.title))
    .map((f, i) => ({
      title: txt(f.title, 90) || 'Файл ' + (i + 1),
      path: String(f.path || ''),
      kind: String(f.kind || 'file') === 'folder' ? 'folder' : 'file',
      clean: f.clean === true ? true : (f.clean === false ? false : null),
      issues: (Array.isArray(f.issues) ? f.issues : []).map((s) => txt(s, 160)).filter(Boolean),
    }));
  const edges = (Array.isArray(raw.edges) ? raw.edges : [])
    .filter((e) => e && e.from && e.to)
    .map((e) => ({ from: String(e.from), to: String(e.to), label: txt(e.label, 40) }));
  const limits = raw.limits && typeof raw.limits === 'object' ? raw.limits : {};
  return {
    version: Number(raw.version) || 0,
    kind: String(raw.result_kind || 'other'),
    labels: {
      block: txt(labels.block, 24) || 'блок',
      blocks: txt(labels.blocks, 24) || 'блоки',
    },
    headline: txt(raw.headline, 240),
    summary: String(raw.summary_md || ''),
    blocks, edges, decisions, files,
    limits: {
      blocks: Number(limits.blocks_max) || 24,
      files: Number(limits.key_files_max) || 5,
      decisions: Number(limits.decisions_max) || 12,
    },
    source: String(raw.source || 'lead'),
    truncated: raw.truncated === true,
  };
}

/** Отпечаток картины: по нему решаем, перерисовывать ли (X2, Д63). */
function fingerprint(pic) {
  if (!pic) return '0';
  return JSON.stringify([pic.version, pic.kind, pic.headline, pic.summary, pic.blocks,
    pic.edges, pic.decisions, pic.files.map((f) => [f.title, f.path, f.clean, f.issues]),
    pic.truncated]);
}

/**
 * Блок картины вверху свода.
 * @param {{ctx: object, rid: string, detail: object, room?: string,
 *          onAnchor?: (anchor: {kind:string,id:string,title:string}) => void}} opts
 * @returns {{element: HTMLElement, update: (detail: object) => void,
 *            mark: (anchor: object|null) => void, data: () => object|null}|null}
 */
export function buildPicture(opts = {}) {
  const o = opts || {};
  const ctx = o.ctx || {};
  const room = String(o.room || (ctx.room && ctx.room.id) || '');
  const onAnchor = typeof o.onAnchor === 'function' ? o.onAnchor : () => {};
  let pic = pictureOf(o.detail);
  if (!pic) return null;
  let fp = fingerprint(pic);
  /** Кнопки блоков текущей схемы — по ним ходит подсветка якоря (без обхода DOM). */
  let tiles = [];

  const element = h('section', {
    class: 'svod-pic', 'data-picture': String(pic.version), 'data-kind': pic.kind,
    'aria-label': 'Картина результата',
  });

  /** Открыть файл картины в контексте комнаты (как ссылки свода). */
  function open(file) {
    if (!file.path) return;
    openArtifactPath(ctx, file.path, room);
  }

  function headRow() {
    return h('div', { class: 'svod-pic__head' },
      h('span', { class: 'svod-pic__kicker' }, icon('map', { size: 13 }), 'Картина результата'),
      pic.version ? h('span', {
        class: 'chip chip--muted svod-pic__ver', title: 'Версия картины',
      }, 'v' + pic.version) : null,
      pic.source === 'derived'
        ? h('span', { class: 'chip chip--info', title: 'Собрана из уже готовых материалов задачи' },
          'из готового') : null);
  }

  /** Компактная статичная схема: блоки подряд, стрелки — только соседние связи. */
  function schema() {
    if (!pic.blocks.length) return null;
    const row = h('div', { class: 'svod-pic__blocks', role: 'list' });
    tiles = [];
    pic.blocks.forEach((b, i) => {
      const next = pic.blocks[i + 1];
      const tile = h('button', {
        type: 'button', class: 'svod-pic__block', 'data-block': b.id,
        'data-status': b.status, role: 'listitem',
        title: (b.text ? b.text + '\n' : '') + 'Выбрать ' + pic.labels.block + ' для сообщения по задаче',
      },
      h('span', { class: 'svod-pic__block-top' },
        h('span', { class: 'svod-pic__num', 'aria-hidden': 'true' }, String(i + 1)),
        h('span', { class: 'svod-pic__bt' }, b.title)),
      h('span', { class: 'chip chip--' + (STATUS_TONE[b.status] || 'muted') + ' svod-pic__bs' },
        STATUS_RU[b.status] || 'не решено'),
      b.text ? h('span', { class: 'svod-pic__fn' }, b.text) : null);
      tile.addEventListener('click', () => onAnchor({ kind: 'block', id: b.id, title: b.title }));
      // Волна 36 (K4): кнопка «к этому пункту» внутри блока свода — без окна.
      const point = pointButton({
        kind: 'svod', ref: b.id,
        label: 'Свод, ' + pic.labels.block + ' «' + txt(b.title, 60) + '»',
        className: 'svod-pic__point',
      });
      const cell = h('div', { class: 'svod-pic__cell' }, tile, point);
      tiles.push(tile);
      row.appendChild(cell);
      if (next && pic.edges.some((e) => e.from === b.id && e.to === next.id)) {
        row.appendChild(h('span', { class: 'svod-pic__arrow', 'aria-hidden': 'true' },
          icon('arrow-right', { size: 12 })));
      }
    });
    return h('div', { class: 'svod-pic__schema', 'data-pic-schema': String(pic.blocks.length) }, row);
  }

  /** Связи, которых нет среди соседних стрелок: одной строкой, без полотна. */
  function extraEdges() {
    const shown = new Set();
    pic.blocks.forEach((b, i) => {
      const next = pic.blocks[i + 1];
      if (next && pic.edges.some((e) => e.from === b.id && e.to === next.id)) {
        shown.add(b.id + '>' + next.id);
      }
    });
    const rest = pic.edges.filter((e) => !shown.has(e.from + '>' + e.to));
    if (!rest.length) return null;
    const titleOf = (id) => {
      const b = pic.blocks.find((x) => x.id === id);
      return b ? txt(b.title, 40) : id;
    };
    return h('div', { class: 'svod-pic__edges small muted' },
      ...rest.map((e) => h('span', { class: 'svod-pic__edge' },
        titleOf(e.from), ' → ', titleOf(e.to), e.label ? ' (' + e.label + ')' : '')));
  }

  function decisionsBlock() {
    if (!pic.decisions.length) return null;
    const list = pic.decisions.slice(0, pic.limits.decisions);
    return h('div', { class: 'svod-pic__decisions' },
      h('span', { class: 'svod-pic__cap' }, 'Действующие решения'),
      h('ul', { class: 'svod-pic__dec-list' },
        ...list.map((d) => h('li', { class: 'svod-pic__dec', title: d.text },
          h('span', { class: 'svod-pic__dec-dot', 'aria-hidden': 'true' }),
          h('span', null, d.text)))));
  }

  function filesBlock() {
    if (!pic.files.length) return null;
    const list = pic.files.slice(0, pic.limits.files);
    return h('div', { class: 'svod-pic__files' },
      h('span', { class: 'svod-pic__cap' }, 'Главные файлы'),
      h('div', { class: 'svod-pic__file-row' },
        ...list.map((f) => {
          const btn = h('button', {
            type: 'button', class: 'svod-pic__file' + (f.clean === false ? ' is-dirty' : ''),
            'data-file': f.path || f.title, title: 'Открыть: ' + f.title,
          },
          icon(f.kind === 'folder' ? 'folder-opened' : 'file-text', { size: 13 }),
          h('span', { class: 'svod-pic__file-t' }, f.title),
          f.clean === false
            ? h('span', {
              class: 'svod-pic__dirty',
              title: 'В файле есть ход обсуждения' + (f.issues.length ? ': ' + f.issues.join('; ') : ''),
            }, icon('warning', { size: 12 }), 'ход обсуждения')
            : (f.clean === true
              ? h('span', { class: 'svod-pic__clean', title: 'Файл чистый: без хода обсуждения' },
                icon('check', { size: 12 }))
              : null));
          btn.addEventListener('click', () => open(f));
          return btn;
        })));
  }

  function note() {
    if (!pic.truncated) return null;
    return h('div', { class: 'svod-pic__note small muted' },
      icon('info', { size: 12 }),
      'Картина усечена по лимитам: ' + pic.blocks.length + ' ' + pic.labels.blocks
      + ', решений ' + pic.decisions.length + ', файлов ' + pic.files.length + '.');
  }

  /** Перерисовать нутро (при совпадении отпечатка — ничего не делаем). */
  function paint() {
    const nodes = [headRow()];
    if (pic.headline) nodes.push(h('p', { class: 'svod-pic__headline' }, pic.headline));
    if (pic.summary) {
      nodes.push(h('div', { class: 'svod-pic__summary' },
        mdBlock(pic.summary, { openPath: (p) => open({ path: p }) })));
    }
    const sc = schema();
    if (sc) nodes.push(sc);
    const ed = extraEdges();
    if (ed) nodes.push(ed);
    const dec = decisionsBlock();
    if (dec) nodes.push(dec);
    const files = filesBlock();
    if (files) nodes.push(files);
    const nt = note();
    if (nt) nodes.push(nt);
    element.replaceChildren(...nodes);
  }

  /** Подсветить выбранный блок (якорь замечания). */
  function mark(anchor) {
    const id = anchor && anchor.kind === 'block' ? String(anchor.id || '') : '';
    for (const node of tiles) {
      const on = id && String(node.getAttribute('data-block') || '') === id;
      if (on) {
        node.classList.add('is-picked');
        node.setAttribute('aria-current', 'true');
      } else {
        node.classList.remove('is-picked');
        node.removeAttribute('aria-current');
      }
    }
  }

  paint();

  return {
    element,
    data: () => pic,
    mark,
    /** Точечное обновление по данным: тот же отпечаток — блок не трогаем. */
    update(detail) {
      const next = pictureOf(detail);
      const nextFp = fingerprint(next);
      if (nextFp === fp) return;
      fp = nextFp;
      if (!next) { element.hidden = true; return; }
      pic = next;
      element.hidden = false;
      element.setAttribute('data-picture', String(pic.version));
      element.setAttribute('data-kind', pic.kind);
      paint();
    },
  };
}

/**
 * Плашка старого свода: картины нет — прежний вид и одна кнопка «Собрать картину».
 * Действие `picture_request` (K2) отправляется через общий механизм сообщения
 * руководителю; текст ошибки сервера — человеческий, без слов-заглушек.
 * @param {{ctx: object, rid: string, detail: object,
 *          onRequest: (btn: HTMLElement) => Promise<boolean>}} opts
 * @returns {HTMLElement|null}
 */
export function buildPictureEmpty(opts = {}) {
  const o = opts || {};
  if (pictureOf(o.detail)) return null;
  const onRequest = typeof o.onRequest === 'function' ? o.onRequest : null;
  const btn = h('button', {
    type: 'button', class: 'btn btn--secondary btn--sm svod-pic-empty__btn',
    'data-action': 'picture-request',
    title: 'Попросить руководителя собрать картину из уже готовых файлов и результатов',
  }, icon('map', { size: 13 }), 'Собрать картину');
  if (onRequest) {
    btn.addEventListener('click', async () => {
      if (btn.disabled) return;
      btn.disabled = true;
      btn.classList.add('is-busy');
      try {
        await onRequest(btn);
      } finally {
        btn.disabled = false;
        btn.classList.remove('is-busy');
      }
    });
  } else {
    btn.disabled = true;
  }
  return h('div', { class: 'svod-pic-empty', 'data-picture': '0' },
    h('span', { class: 'svod-pic-empty__text' },
      icon('info', { size: 12 }),
      'Картины ещё нет — свод текстовый.'),
    h('div', { class: 'spacer' }),
    btn);
}

export default { buildPicture, buildPictureEmpty, pictureOf, anchorWord, PIC_CSS, STATUS_RU };
