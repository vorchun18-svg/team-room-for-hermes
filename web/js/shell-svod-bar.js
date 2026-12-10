/**
 * shell-svod-bar.js — липкая панель свода (волна 25, пакет L1, R5 §7.6;
 * переделка W25.5: одно место управления вместо двух).
 *
 * Одна строка 40 px вверху области прокрутки, и в ней ВСЁ управление сводом:
 *   слева  «Свод» + переключатель версий v1|v2|v3 + тихая пометка «актуально»;
 *   справа «Доработать · Копировать · Ещё ▾».
 * Внутри карточки свода переключателя версий и строки «Актуально на …» больше
 * нет — иначе человек видел два места с одними и теми же данными.
 *
 * При виде < 900 (режимы m/s/xs) «Обновить свод сейчас» уходит в меню «Ещё ▾»,
 * а счётчики «раньше / позже» — в подсказку. Сама строка версий остаётся на
 * любом виде: волна 37 (Д94) показывает три последние версии с листанием
 * («в начало», «назад», «вперёд», «к последней», стрелки ← →), подписью
 * «версия N из M» и счётчиками «раньше: K / позже: L». Выбранная версия всегда
 * видна; на задаче с 30 версиями строка не переносится и не вылезает за край.
 *
 * Дублирования логики нет: кнопки панели нажимают кнопки карточки свода
 * (`[data-action=revise|copy]`), обновление — та же функция `refreshSvod()`
 * из request-answer.js, меню экспорта — тот же `exportGroup()`.
 * Если свода ещё нет — панели нет: пустая строка над содержимым не нужна.
 */

import { h } from './util.js';
import { icon } from './icons.js';
import { segmented } from './ui.js';
import { exportGroup } from './views/request-export.js';
import { synthesisOf, latestVersion, versionsOf } from './views/request-util.js';
import { focusMessage } from './views/message-point.js';
import { SVOD_RU } from './text-ru.js';

/** Высота панели, px: то же число в `--req-bar-h` (tokens.css) и в CSS. */
export const BAR_H = 40;

/**
 * Подпись состояния свода для панели: «Свод · v3».
 * @param {object} detail карточка задачи
 * @returns {string} '' — свода нет
 */
export function barLabel(detail) {
  const s = synthesisOf(detail);
  const v = latestVersion(s);
  if (!v) return '';
  return 'Свод · v' + v;
}

/** Свод актуален или отстаёт — для тихой пометки в панели. */
export function barNote(detail) {
  const s = synthesisOf(detail);
  const live = s && s.live && typeof s.live === 'object' ? String(s.live.state || '') : '';
  if (live === 'stale' || live === 'pending' || live === 'waiting_cards') return 'отстаёт';
  return '';
}

/** Номера версий свода по возрастанию: `[1, 2, 3]`. Дубли в истории сервера
 *  схлопываются: иначе в строке было бы два чипа v2 и счётчики «раньше/позже»
 *  считали бы одну и ту же версию дважды. */
export function barVersions(detail) {
  const list = versionsOf(synthesisOf(detail));
  const seen = new Set();
  const out = [];
  for (const item of list) {
    const n = Number(item && item.version);
    if (!(n > 0) || seen.has(n)) continue;
    seen.add(n);
    out.push(n);
  }
  return out.sort((a, b) => a - b);
}

/**
 * Короткое слово о состоянии свода (одно, без повторов): «актуально» /
 * «отстаёт» / «обновляется…» / «ждёт команду».
 * @param {object} detail
 * @returns {string} '' — живого свода нет (старый сервер)
 */
export function barLiveWord(detail) {
  const s = synthesisOf(detail);
  const live = s && s.live && typeof s.live === 'object' ? s.live : null;
  if (!live) return '';
  const state = String(live.state || '') || 'fresh';
  if (state === 'fresh') return 'актуально';
  if (state === 'updating') return 'обновляется…';
  if (state === 'waiting_cards') return 'ждёт команду';
  if (state === 'pending' || state === 'stale') return 'отстаёт';
  return '';
}

/** Полная подпись состояния (как её пишет сервер) — для подсказки. */
export function barLiveTitle(detail) {
  const s = synthesisOf(detail);
  const live = s && s.live && typeof s.live === 'object' ? s.live : null;
  if (!live) return '';
  return String(live.text || '').trim() || barLiveWord(detail);
}

/**
 * Текущая версия: выбранная человеком, иначе последняя.
 *
 * Выбор принимается только если такая версия ЕСТЬ в истории: страница помнит
 * номер, а история за это время могла пересобраться (версию убрали). Иначе
 * строка версий показывала «версия 3 из 4», ставила окно на последнюю версию и
 * оставляла все три чипа неактивными — выбранной версии на экране не было.
 *
 * @param {object} detail
 * @param {number} picked `state.version` страницы (0 — не выбирали)
 * @returns {number}
 */
export function barCurrent(detail, picked) {
  const list = barVersions(detail);
  const latest = list.length ? list[list.length - 1] : 0;
  const n = Number(picked) || 0;
  return n > 0 && list.includes(n) ? n : latest;
}

/** Сколько версий показывать в строке одновременно (Д94). */
export const VERS_WINDOW = 3;

/**
 * Окно версий для строки свода (Д94): последние `VERS_WINDOW`, остальные —
 * листанием. Выбранная версия ВСЕГДА внутри окна: окно кончается на ней, а у
 * начала списка прижимается вправо, поэтому «последние три» видны по умолчанию.
 *
 * @param {number[]} versions номера по возрастанию
 * @param {number} current выбранный номер (0/чужой — последняя)
 * @returns {{total:number,index:number,current:number,visible:number[],start:number,
 *   before:number,after:number,posText:string,sideText:string,
 *   canFirst:boolean,canPrev:boolean,canNext:boolean,canLast:boolean}}
 */
export function versionWindow(versions, current) {
  const list = (Array.isArray(versions) ? versions : [])
    .map((n) => Number(n)).filter((n) => Number.isFinite(n) && n > 0)
    .sort((a, b) => a - b);
  const total = list.length;
  if (!total) {
    return {
      total: 0, index: -1, current: 0, visible: [], start: 0, before: 0, after: 0,
      posText: '', sideText: '', canFirst: false, canPrev: false, canNext: false, canLast: false,
    };
  }
  let index = list.indexOf(Number(current));
  if (index < 0) index = total - 1;
  const count = Math.min(VERS_WINDOW, total);
  let start = Math.max(0, index - (count - 1));
  start = Math.min(start, total - count);
  const visible = list.slice(start, start + count);
  const before = start;
  const after = total - start - count;
  return {
    total, index, current: list[index], visible, start, before, after,
    // N — ПОРЯДКОВЫЙ номер версии среди всех (у обычной истории 1…M он совпадает
    // с номером версии). Номер самой версии в подписи давал «версия 5 из 4»,
    // когда в истории есть пропуски.
    posText: 'версия ' + (index + 1) + ' из ' + total,
    sideText: 'раньше: ' + before + ' / позже: ' + after,
    canFirst: index > 0,
    canPrev: index > 0,
    canNext: index < total - 1,
    canLast: index < total - 1,
  };
}

/**
 * Панель действий. Возвращает `null`, когда показывать нечего (свода нет).
 * @param {{ctx: object, rid: string, getDetail: () => object, root: HTMLElement,
 *          getVersion?: () => number, onVersion?: (n: number) => void,
 *          onRefresh?: () => void}} opts
 * @returns {HTMLElement|null}
 */
export function buildSvodBar(opts = {}) {
  const detail = opts.getDetail ? opts.getDetail() : null;
  const label = barLabel(detail);
  if (!label) return null;
  const note = barNote(detail);
  const root = opts.root || null;
  const versions = barVersions(detail);
  const current = barCurrent(detail, opts.getVersion ? opts.getVersion() : 0);
  const liveWord = barLiveWord(detail);
  const liveTitle = barLiveTitle(detail);
  // «отстаёт» пишем один раз: либо словом живого свода, либо (старый сервер,
  // без `synthesis.live`) прежней пометкой — дубль в одной строке не нужен.
  const noteText = liveWord ? '' : note;
  const liveState = String((synthesisOf(detail).live || {}).state || 'fresh');
  let barEl = null;
  // Строка-сообщение панели: видна, когда кнопки карточки сейчас нет (Д56).
  const missing = h('span', {
    class: 'req-bar__missing', hidden: true, role: 'status', 'aria-live': 'polite',
  });

  /**
   * Кнопка карточки свода — ищем В МОМЕНТ НАЖАТИЯ в живом документе (Д56).
   *
   * Дефект 56: панель держала ссылку на прежнюю версию страницы, а карточка
   * перерисовывалась — кнопка была отключена от документа (`isConnected` false),
   * `click()` уходил в пустоту и человек не видел ничего. Поэтому сначала
   * пробуем свежий корень страницы, затем сам документ, и только живые кнопки.
   *
   * @param {string} action `data-action` карточки
   * @returns {HTMLElement|null}
   */
  const findCardButton = (action) => {
    const selectors = [
      `.req-answer__foot [data-action="${action}"]`,
      `[data-action="${action}"]`,
    ];
    const scopes = [];
    if (root && root.isConnected !== false && typeof root.querySelectorAll === 'function') {
      scopes.push(root);
    }
    const doc = (typeof document !== 'undefined') ? document : null;
    if (doc && typeof doc.querySelectorAll === 'function') scopes.push(doc);
    // Панель уже в документе, а её корень — нет: ищем от ближайшей живой страницы.
    if (barEl && barEl.isConnected && typeof barEl.closest === 'function') {
      const live = barEl.closest('.req') || barEl.ownerDocument || null;
      if (live && typeof live.querySelectorAll === 'function') scopes.unshift(live);
    }
    for (const scope of scopes) {
      for (const selector of selectors) {
        let list = [];
        try {
          list = scope.querySelectorAll(selector);
        } catch (err) {
          list = [];
        }
        for (const node of list) {
          if (!node || node.disabled) continue;
          if (node.isConnected === false) continue;
          return node;
        }
      }
    }
    return null;
  };

  /** Понятное сообщение, когда кнопки карточки сейчас нет (правило «без тупиков»). */
  const sayMissing = (what) => {
    const text = `Кнопка «${what}» сейчас недоступна: карточка свода не найдена. `
      + 'Обновите страницу и попробуйте снова.';
    if (typeof opts.onMissing === 'function') {
      try { opts.onMissing(text); return; } catch (err) { /* ниже — обычный путь */ }
    }
    if (missing) {
      missing.textContent = text;
      missing.hidden = false;
    }
    const toast = opts.ctx && typeof opts.ctx.toast === 'function' ? opts.ctx.toast : null;
    if (toast) toast(text, 'warn');
  };

  /**
   * «Сообщение по задаче» ищем В МОМЕНТ НАЖАТИЯ (волна 36): поле одно и живёт
   * внизу страницы; страница перерисовывается, ссылка на прежний узел умирает.
   * @returns {boolean} нашли ли поле
   */
  const findDiscussField = () => focusMessage((typeof document !== 'undefined') ? document : null);

  /** Кнопка «Сообщение»: единственное поле внизу страницы — туда и ведём. */
  const pressDiscuss = () => {
    if (!findDiscussField()) sayMissing('Сообщение по задаче');
  };

  /** Нажать кнопку карточки свода: одна реализация действия, два места нажатия. */
  const press = (action, what) => () => {
    const btn = findCardButton(action);
    if (btn) {
      btn.click();
      return;
    }
    sayMissing(what);
  };

  /** Выбор версии делает страница (то же состояние, что у карточки). */
  const pickVersion = (val) => {
    const n = Number(val) || 0;
    if (!n || n === current || typeof opts.onVersion !== 'function') return;
    opts.onVersion(n);
  };

  /* Строка версий (Д94): окно из трёх последних + листание. */
  const win = versionWindow(versions, current);

  /** Кнопка листания версий: одна реализация действия для мыши и клавиш. */
  const versNav = (kind, iconName, label, disabled) => h('button', {
    type: 'button', class: 'req-bar__vnav', 'data-vers': kind,
    title: label, 'aria-label': label,
    disabled: disabled ? true : null,
    onclick: () => {
      const at = win.index;
      if (kind === 'first') pickVersion(versions[0]);
      else if (kind === 'last') pickVersion(versions[versions.length - 1]);
      else if (kind === 'prev' && at > 0) pickVersion(versions[at - 1]);
      else if (kind === 'next' && at < versions.length - 1) pickVersion(versions[at + 1]);
    },
  }, icon(iconName, { size: 11 }));

  /* Переключатель версий в панели — только когда версий больше одной. */
  const versSwitch = versions.length < 2 ? null : (() => {
    try {
      const el = h('span', {
        class: 'req-bar__vers', 'data-bar-versions': '',
        // `data-key`/`data-keep` — чтобы после перерисовки страницы фокус
        // вернулся на строку версий и стрелки работали подряд (live-patch.js).
        'data-key': 'svod-vers', 'data-keep': 'svod-vers',
        role: 'group', tabindex: '0',
        'aria-label': 'Версии свода: ' + win.posText + '. ' + win.sideText
          + '. Стрелки влево и вправо листают версии',
      },
      versNav('first', 'chevron-left', 'В начало: версия ' + versions[0], !win.canFirst),
      versNav('prev', 'arrow-left', win.canPrev
        ? 'Назад: версия ' + versions[win.index - 1] : 'Назад: это первая версия', !win.canPrev),
      segmented({
        options: win.visible.map((v) => ({ value: String(v), label: 'v' + v })),
        // Активен именно показанный номер: `current` страницы мог устареть
        // (версии убрали из истории) — тогда ни один чип не был бы выбран.
        value: String(win.current),
        onchange: pickVersion,
      }),
      versNav('next', 'arrow-right', win.canNext
        ? 'Вперёд: версия ' + versions[win.index + 1] : 'Вперёд: это последняя версия', !win.canNext),
      versNav('last', 'chevron-right', 'К последней: версия ' + versions[versions.length - 1], !win.canLast),
      h('span', {
        class: 'req-bar__vers-pos', 'data-vers-pos': '',
        title: win.posText + ' · ' + win.sideText + ' · стрелки ← → листают версии',
      }, win.posText),
      h('span', { class: 'req-bar__vers-side', 'data-vers-side': '' }, win.sideText));
      // Стрелки листают ВСЕ версии, а не только три видимые: перехватываем
      // событие в фазе захвата, пока его не разобрал segmented (иначе он
      // ходил бы по кругу внутри окна).
      el.addEventListener('keydown', (ev) => {
        const key = String((ev && ev.key) || '');
        const kind = key === 'ArrowLeft' ? 'prev'
          : key === 'ArrowRight' ? 'next'
            : key === 'Home' ? 'first'
              : key === 'End' ? 'last' : '';
        if (!kind) return;
        if (typeof ev.preventDefault === 'function') ev.preventDefault();
        if (typeof ev.stopPropagation === 'function') ev.stopPropagation();
        const btn = el.querySelector('[data-vers="' + kind + '"]');
        if (btn && !btn.disabled) btn.click();
      }, true);
      return el;
    } catch (err) {
      console.warn('[request] версии в панели:', err);
      return null;
    }
  })();

  /* Пункты меню «Ещё ▾»: «Второе мнение» и обновление свода. Версии живут
     только в строке версий — второй список на 30 пунктов в меню не нужен. */
  const extra = [];
  // W29B-Q4: «Второе мнение» — та же кнопка, что в блоке под сводом (одна
  // реализация на два места нажатия). Пока блока нет (страница ещё строится) —
  // пункт просто ничего не делает, второй копии окна не заводим.
  extra.push(h('button', {
    type: 'button', class: 'btn btn--ghost btn--sm req-export__btn req-bar__so-item',
    'data-bar': 'second-opinion',
    title: 'Попросить другую модель проверить свод: только расхождения, свод не меняется',
    onclick: press('second-opinion', 'Второе мнение'),
  }, icon('shield', { size: 13 }), h('span', null, 'Второе мнение…')));
  if (typeof opts.onRefresh === 'function') {
    extra.push(h('button', {
      type: 'button',
      class: 'btn btn--ghost btn--sm req-export__btn req-bar__refresh-item',
      'data-bar': 'refresh', title: SVOD_RU.refreshHint,
      onclick: () => opts.onRefresh(),
    }, icon('refresh', { size: 13 }), h('span', null, 'Обновить свод сейчас')));
  }

  const bar = h('div', { class: 'req-bar', 'data-svod-bar': '', role: 'toolbar', 'aria-label': 'Действия со сводом' },
    h('span', { class: 'req-bar__label' },
      h('span', { class: 'req-bar__dot', 'aria-hidden': 'true' }),
      h('span', { class: 'req-bar__label-text' }, versions.length > 1 ? 'Свод' : label),
      noteText ? h('span', { class: 'req-bar__note' }, noteText) : null),
    versSwitch,
    liveWord ? h('span', {
      class: 'req-bar__live', 'data-bar-live': liveState, title: liveTitle,
      role: 'status', 'aria-live': 'polite',
    }, liveWord) : null,
    missing,
    h('span', { class: 'req-bar__spacer' }),
    h('button', {
      type: 'button', class: 'btn btn--secondary btn--sm req-bar__revise', 'data-bar': 'discuss',
      title: 'Перейти к полю «Сообщение по задаче» внизу страницы: оно уходит руководителю по всей задаче',
      onclick: pressDiscuss,
    }, icon('comment-draft', { size: 13 }), h('span', { class: 'req-bar__btn-text' }, 'Сообщение')),
    h('button', {
      type: 'button', class: 'btn btn--secondary btn--sm req-bar__copy', 'data-bar': 'copy',
      title: 'Скопировать текст свода', onclick: press('copy', 'Копировать'),
    }, icon('copy', { size: 13 }), h('span', { class: 'req-bar__btn-text' }, 'Копировать')),
    h('div', { class: 'req-bar__more' },
      exportGroup(opts.ctx || {}, opts.rid || '', { label: 'Ещё', extra })));

  barEl = bar;
  return bar;
}

export default {
  buildSvodBar, barLabel, barNote, barVersions, barLiveWord, barLiveTitle, barCurrent,
  versionWindow, VERS_WINDOW, BAR_H,
};
