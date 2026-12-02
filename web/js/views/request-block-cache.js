/**
 * request-block-cache.js — точечное обновление страницы задачи по отпечаткам блоков (W33-X2, Д63).
 *
 * Зачем: страница задачи опрашивается каждые 5 с (`POLL_ACTIVE` в request.js) и
 * раньше собирала всё дерево заново на каждый ответ. Даже когда менялся один
 * блок, новые узлы строились для всех: карта теряла масштаб и выбранный узел,
 * свод мигал, поле ввода пересоздавалось.
 *
 * Как: у каждого блока страницы есть СВОЙ отпечаток данных (`signature`).
 * `take(key, signature, build)` возвращает прежний узел, если отпечаток тот же,
 * и собирает новый только когда данные блока правда изменились. Сравнение —
 * по данным, а не по DOM: подписи вроде «5 минут назад» не считаются изменением.
 *
 * Правила:
 *  * `build()` может вернуть `null` (блока нет по данным) — такой ответ не
 *    запоминается: когда данные появятся, блок соберётся;
 *  * отпечаток считается по тем полям, которые блок читает; лишние поля в него
 *    не попадают, иначе блок пересобирался бы от чужих изменений;
 *  * при смене задачи/архивации/версии свода отпечаток меняется или кэш
 *    сбрасывается (`reset`) — устаревшее на экран не попадает.
 *
 * Модуль не знает про DOM: только хранит узлы, которые ему дали.
 */

/** Устойчивая подпись значения: ключи объектов сортируются, `undefined` пропускается. */
export function blockSignature(value) {
  return JSON.stringify(stableValue(value));
}

function stableValue(value, depth = 0) {
  if (depth > 24 || value === null || typeof value !== 'object') {
    if (typeof value === 'function') return '[fn]';
    if (typeof value === 'undefined') return null;
    return value === undefined ? null : value;
  }
  if (Array.isArray(value)) return value.map((item) => stableValue(item, depth + 1));
  const out = {};
  for (const key of Object.keys(value).sort()) {
    const item = value[key];
    if (typeof item === 'undefined' || typeof item === 'function') continue;
    out[key] = stableValue(item, depth + 1);
  }
  return out;
}

/**
 * Кэш узлов блоков страницы.
 * @param {{limit?: number}} [opts]
 */
export function createBlockCache(opts = {}) {
  const limit = Math.max(2, Number(opts.limit) || 40);
  const entries = new Map();   // key → {sig, el}
  const stats = { reused: 0, built: 0, changed: 0 };
  const changed = [];          // какие блоки пересобирались — для проверки и отладки

  /**
   * Место блока в новом дереве, пока прежний узел остаётся на экране.
   *
   * Почему не отдаём сам узел: сборка новой страницы сначала кладёт узлы в
   * отдельное дерево, и живой узел переехал бы туда до сверки — карта потеряла
   * бы место, а сверка приняла бы его за пропавший. Поэтому в новое дерево идёт
   * пустая «бирка» с `data-keep-tree`: `applyLivePatch` узнаёт такой узел и
   * оставляет прежний со всем его состоянием (масштаб, выбранный узел, курсор).
   */
  function holderFor(el, key) {
    const doc = (typeof document !== 'undefined') ? document : null;
    const tag = (el && el.localName) ? String(el.localName) : 'div';
    const holder = doc && typeof doc.createElement === 'function' ? doc.createElement(tag) : null;
    if (!holder) return el;
    holder.setAttribute('data-keep-tree', '');
    holder.setAttribute('data-block-holder', String(key));
    holder.setAttribute('aria-hidden', 'true');
    return holder;
  }

  function detach(el) {
    try {
      if (el && el.parentNode && typeof el.parentNode.removeChild === 'function') {
        el.parentNode.removeChild(el);
      }
    } catch { /* узел уже вне документа */ }
  }

  return {
    /**
     * Взять узел блока: прежний при совпадении отпечатка, иначе — новый.
     * @param {string} key имя блока (`map`, `svod`, `plan`, …)
     * @param {*} signature отпечаток данных блока
     * @param {() => (Element|null)} build сборка блока
     * @returns {Element|null} узел для нового дерева (прежний — «биркой»)
     */
    slot(key, signature, build) {
      const k = String(key || 'block');
      const sig = typeof signature === 'string' ? signature : blockSignature(signature);
      const hit = entries.get(k);
      if (hit && hit.sig === sig && hit.el) {
        stats.reused += 1;
        // Освежаем порядок вытеснения: давно не нужные блоки уходят первыми.
        entries.delete(k);
        entries.set(k, hit);
        return holderFor(hit.el, k);
      }
      const el = typeof build === 'function' ? build() : null;
      stats.built += 1;
      if (hit) {
        // Данные изменились (или блок исчез): старый узел убираем сами, иначе
        // сверка приняла бы его за неизменённый и новый не поставила бы.
        detach(hit.el);
        entries.delete(k);
        stats.changed += 1;
        changed.push(k);
      }
      if (el === null || el === undefined) return null;
      try { el.setAttribute('data-keep-tree', ''); } catch { /* не элемент */ }
      entries.set(k, { sig, el });
      while (entries.size > limit) {
        const oldest = entries.keys().next().value;
        entries.delete(oldest);
      }
      return el;
    },
    /** Взять узел блока напрямую (без «бирки»): для проверок и простых мест. */
    take(key, signature, build) {
      const k = String(key || 'block');
      const sig = typeof signature === 'string' ? signature : blockSignature(signature);
      const hit = entries.get(k);
      if (hit && hit.sig === sig && hit.el) {
        stats.reused += 1;
        entries.delete(k);
        entries.set(k, hit);
        return hit.el;
      }
      const el = typeof build === 'function' ? build() : null;
      stats.built += 1;
      if (hit) { entries.delete(k); stats.changed += 1; changed.push(k); }
      if (el === null || el === undefined) return null;
      entries.set(k, { sig, el });
      return el;
    },
    /** Живой узел блока по имени (для подстановки «бирки», если она всё же попала в DOM). */
    node(key) {
      const hit = entries.get(String(key || 'block'));
      return hit ? hit.el : null;
    },
    /** Забыть блок (например, он больше не показывается). */
    drop(key) {
      return entries.delete(String(key || 'block'));
    },
    /** Забыть всё: другая задача, выход со страницы. */
    reset() {
      entries.clear();
      changed.length = 0;
    },
    size() { return entries.size; },
    /** Счётчики: `reused` — узлы взяты прежние, `changed` — пересобраны. */
    stats() { return { ...stats, size: entries.size }; },
    /** Имена блоков, пересобранных с прошлого вызова `changes()`. */
    changes() { return changed.splice(0, changed.length); },
  };
}

export default { blockSignature, createBlockCache };
