/**
 * report-build.js — резервная сборка отчёта по РЕЗУЛЬТАТУ (волна 35, Д85).
 *
 * Раньше этот модуль собирал снимок хода работы: этапы, вопросы, решения,
 * карточки исполнителей и файлы. Решение Михаила: таких вкладок в отчёте нет
 * вовсе — ход работы виден в Hermes. Теперь здесь только результат задачи:
 * строка «Что будет результатом» из ТЗ (тип + что + файл).
 *
 * Модуль — резерв: основной отчёт собирает сервер (`report_build`) по тексту
 * результата. Если сервер старой версии отчёта не вернул, приложение честно
 * показывает, что результатом считается, и не подменяет его процессом.
 */

import { specModel } from './task-plan-model.js';

function text(value, limit = 400) {
  const s = String(value === null || value === undefined ? '' : value).replace(/\s+/g, ' ').trim();
  return s.length > limit ? `${s.slice(0, limit - 1)}…` : s;
}

/**
 * Собрать отчёт по результату задачи.
 * @param {object} detail RequestDetail (GET /api/requests/{id})
 * @returns {{version:number,title:string,subtitle:string,summary:string,blocks:Array}}
 */
export function buildReportFromTask(detail) {
  const d = detail && typeof detail === 'object' ? detail : {};
  const spec = specModel(d.spec);
  const title = text(d.title_short || d.title || 'Задача', 120);
  const result = spec.result;
  const kindLabel = result.kindLabel || 'результат';
  const what = text(result.what || '', 600);
  const path = String(result.path || '').trim();

  const blocks = [];
  if (!result.present && !spec.resultMissing) {
    blocks.push({
      type: 'callout', tone: 'warn', title: 'Результат ещё не зафиксирован',
      md: 'В ТЗ нет строки «Что будет результатом». Отчёт по ходу работы не строится: '
        + 'укажите результат — и отчёт соберётся по нему.',
    });
    return {
      version: 1,
      title: `Отчёт по задаче: ${title}`,
      subtitle: 'Собран приложением · модели не вызывались',
      summary: `По задаче «${title}» результат пока не определён.`,
      blocks,
    };
  }

  blocks.push({
    type: 'callout', tone: 'info', title: 'Отчёт по результату',
    md: `Собран по строке «Что будет результатом»: ${kindLabel}${what ? ' — ' + what : ''}. `
      + 'Модели не вызывались.',
  });
  blocks.push({ type: 'heading', text: 'Что будет результатом', level: 2 });
  blocks.push({
    type: 'text',
    md: what ? `**${kindLabel[0].toUpperCase() + kindLabel.slice(1)}.** ${what}` : `**${kindLabel}.**`,
  });
  if (path) {
    blocks.push({
      type: 'links', title: 'Где лежит результат',
      items: [{ title: path.split(/[\\/]/).filter(Boolean).pop() || path, path }],
    });
  }
  blocks.push({
    type: 'callout', tone: 'warn', title: 'Полный разбор собирает сервер',
    md: 'Сервер раскладывает текст результата по частям: что из чего следует, '
      + 'существенные условия, на что обратить внимание. Здесь показано только '
      + 'определение результата — без выдумок и без хода работы.',
  });

  return {
    version: 1,
    title: `Отчёт по задаче: ${title}`,
    subtitle: 'По результату · модели не вызывались',
    summary: `Результат задачи: ${kindLabel}${what ? ' — ' + what : ''}.`,
    blocks,
  };
}

export default buildReportFromTask;
