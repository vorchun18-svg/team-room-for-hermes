/**
 * report-result.js — отчёт по РЕЗУЛЬТАТУ: подписи, кандидаты и защитный фильтр
 * процесса (волна 35, Д85).
 *
 * Решение Михаила: интерактивный отчёт строится по результату задачи (строка
 * «Что будет результатом» в ТЗ → ключевой файл → итоговый свод), а вкладок о
 * ходе работы в нём НЕТ ВООБЩЕ. Сервер нового контракта их не присылает, но
 * клиент обязан не рисовать их и от старого сервера — иначе дубли хода работы
 * вернутся на экран молча.
 *
 * Здесь только чистые функции: ни DOM, ни сети. Их проверяют
 * `tests/w35-c-report.test.mjs` и `tests/w35-c-spec.test.mjs`.
 */

/** Виды источника отчёта (контракт волны 35). */
export const SOURCE_KIND_RU = {
  spec: 'Строка ТЗ',
  file: 'Файл результата',
  svod: 'Итоговый свод',
};

/** Виды результата задачи (Д85, решение 2). */
export const RESULT_KIND_RU = {
  document: 'документ',
  answer: 'ответ',
  changes: 'набор изменений',
  action: 'действие',
};

/**
 * Заголовки вкладок хода работы. Сравнение — по нормализованному заголовку,
 * поэтому «Ход работы», «ход  работы» и «Ход работы (12)» — одно и то же.
 * «Файлы» входит в список: так называлась процессная вкладка старой сборки.
 */
export const PROCESS_TAB_TITLES = [
  'решения', 'этапы', 'кто чем занят', 'вопросы', 'ход работы', 'ход дела',
  'файлы-процесс', 'файлы процесса', 'файлы', 'карточки исполнителей',
  'как делали', 'процесс', 'процесс работы', 'работа по задаче',
];

/** Нормализация заголовка вкладки: регистр, ё, пунктуация, хвостовые числа. */
export function normalizeTitle(title) {
  return String(title === null || title === undefined ? '' : title)
    .toLowerCase()
    .replace(/ё/g, 'е')
    .replace(/[«»"'`]/g, '')
    .replace(/\((?:[^)]*)\)/g, ' ')
    .replace(/[^a-zа-я0-9\s-]/gi, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

/** Вкладка — о ходе работы? (её в отчёте по результату быть не должно) */
export function isProcessTab(title) {
  const norm = normalizeTitle(title);
  if (!norm) return false;
  if (PROCESS_TAB_TITLES.includes(norm)) return true;
  // «Ход работы по задаче», «Этапы работы» — тот же процесс, другая приписка.
  return PROCESS_TAB_TITLES.some((bad) => bad.length > 4 && norm.startsWith(bad + ' '));
}

/** Отфильтровать вкладки: вернуть только вкладки результата. */
export function filterProcessTabs(tabs) {
  const list = Array.isArray(tabs) ? tabs : [];
  const kept = [];
  let dropped = 0;
  for (const tab of list) {
    if (!tab || typeof tab !== 'object') continue;
    if (isProcessTab(tab.title)) { dropped += 1; continue; }
    kept.push(tab);
  }
  return { tabs: kept, dropped };
}

/**
 * Убрать процессные вкладки из спецификации reportkit (вложенные `tabs` тоже).
 * @param {object} spec спецификация {title, blocks:[...]}
 * @returns {{spec:object, dropped:number, keptTabs:number}}
 */
export function filterReportSpec(spec) {
  const src = spec && typeof spec === 'object' ? spec : {};
  let dropped = 0;
  let keptTabs = 0;

  const walk = (block) => {
    if (!block || typeof block !== 'object') return block;
    if (String(block.type || '') === 'tabs') {
      const res = filterProcessTabs(block.tabs);
      dropped += res.dropped;
      keptTabs += res.tabs.length;
      if (!res.tabs.length) return null; // только процесс — блок не рисуем
      return Object.assign({}, block, { tabs: res.tabs });
    }
    if (Array.isArray(block.blocks)) {
      const inner = block.blocks.map(walk).filter(Boolean);
      return Object.assign({}, block, { blocks: inner });
    }
    return block;
  };

  const blocks = (Array.isArray(src.blocks) ? src.blocks : []).map(walk).filter(Boolean);
  return { spec: Object.assign({}, src, { blocks }), dropped, keptTabs };
}

/** Один кандидат источника — всегда одной формы. */
function candidate(raw) {
  const c = raw && typeof raw === 'object' ? raw : {};
  const kind = ['spec', 'file', 'svod'].includes(String(c.kind)) ? String(c.kind) : 'file';
  const label = String(c.label || c.title || '').trim()
    || SOURCE_KIND_RU[kind] || 'Источник';
  const path = c.path === null || c.path === undefined ? null : String(c.path).trim();
  return { kind, label, path: path || null };
}

/**
 * Кандидаты «что считать результатом»: серверные (question.candidates) главнее,
 * иначе — понятный набор по умолчанию: строка ТЗ, итоговый свод и ключевые
 * файлы из «Картины результата».
 *
 * @param {object|null} payload ответ GET /api/requests/{id}/report
 * @param {object|null} detail деталь задачи (нужна для `picture.key_files`)
 * @returns {Array<{kind:string,label:string,path:string|null}>}
 */
export function reportCandidates(payload, detail) {
  const p = payload && typeof payload === 'object' ? payload : {};
  const fromServer = p.question && Array.isArray(p.question.candidates)
    ? p.question.candidates : null;
  const out = [];
  const seen = new Set();
  const push = (raw) => {
    const c = candidate(raw);
    const key = c.kind + '|' + c.path + '|' + c.label;
    if (seen.has(key)) return;
    seen.add(key);
    out.push(c);
  };

  if (fromServer && fromServer.length) {
    for (const c of fromServer) push(c);
    return out;
  }

  push({ kind: 'spec', label: 'Строка ТЗ', path: null });
  push({ kind: 'svod', label: 'Итоговый свод', path: null });
  const files = detail && detail.picture && Array.isArray(detail.picture.key_files)
    ? detail.picture.key_files : [];
  for (const f of files.slice(0, 8)) {
    if (!f || typeof f !== 'object') continue;
    if (String(f.kind || 'file') === 'folder') continue;
    const path = String(f.path || '').trim();
    if (!path) continue;
    push({ kind: 'file', label: String(f.title || f.path || 'Файл результата').trim(), path });
  }
  return out;
}

/** Источник, по которому построен отчёт: `source` главнее `built_from`. */
export function sourceOf(payload) {
  const p = payload && typeof payload === 'object' ? payload : {};
  const report = p.report && typeof p.report === 'object' ? p.report : null;
  const a = p.source && typeof p.source === 'object' ? p.source : null;
  const b = (report && report.built_from && typeof report.built_from === 'object'
    ? report.built_from : null)
    || (p.built_from && typeof p.built_from === 'object' ? p.built_from : null);
  const src = a || b || null;
  if (!src) return { kind: '', label: '', path: null, clean: null };
  const kind = String(src.kind || '');
  // W35-fix2: чистота источника приходит от сервера (`built_from.clean`).
  // Нет поля — не показываем метку; false — «есть черновые пометки».
  let clean = null;
  if (a && typeof a.clean === 'boolean') clean = a.clean;
  else if (b && typeof b.clean === 'boolean') clean = b.clean;
  return {
    kind,
    label: String(src.label || '').trim() || SOURCE_KIND_RU[kind] || 'Источник',
    path: src.path === null || src.path === undefined ? null : String(src.path) || null,
    clean,
  };
}
