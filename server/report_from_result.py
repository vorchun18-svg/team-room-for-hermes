# -*- coding: utf-8 -*-
"""Отчёт ПО РЕЗУЛЬТАТУ задачи (волна 35, Д85; решение Михаила).

Что делает
----------
``build_from_result(resolved)`` — чистая функция: на вход разобранный источник
(``server/result_source.resolve``), на выход — спецификация reportkit. Модели
НЕ вызываются: разбор Markdown по заголовкам, таблицам, спискам и ключевым
словам, стоимость 0. Сборка детерминированная: один и тот же текст даёт один и
тот же отчёт.

Правила (решения Михаила, окончательные)
----------------------------------------
* Вкладок о ХОДЕ РАБОТЫ нет вообще: «Ход работы», «Решения», «Кто чем занят»,
  «Вопросы», «Этапы», «Как делали», «Файлы» — запрещены. Отчёт раскрывает сам
  результат.
* Каждый пункт и каждая вкладка несут ссылку на место в тексте результата:
  ``source_ref = {line, quote}`` (цитата ≤ 120 знаков). Пункт без опоры в тексте
  отбрасывается — поэтому все пункты строятся ТОЛЬКО из строк результата.
* Вверху — callout «Построен по: <источник>» и подсказка «Это не тот результат»;
  в спецификации — ``built_from {kind, label, path, hash}``.

Шаблоны по виду результата
--------------------------
* ``document`` — о чём и цели, состав, связи («что из чего следует»), требования,
  какие вопросы закрывает, на что обратить внимание, что открыто;
* ``answer`` — вывод, варианты и сравнение, почему выбран, риски;
* ``changes`` — что умеет, как проверить, что затронуто;
* ``action`` — что сделано, кому, когда, ответ.

Типы блоков — только существующие в reportkit (heading, text, callout, stats,
table, checklist, links, graph, tabs). ``source_ref`` и ``built_from`` —
дополнительные поля поверх контракта: рендерер их не ломает, клиент может
показать ссылку на строку.

Данные вымышленные (кофейня, химчистка, грузоперевозки).
"""
from __future__ import annotations

import re

try:                                     # пакетный и «плоский» импорт
    from . import report_from_task as base
    from .result_source import KIND_RU
except ImportError:                      # pragma: no cover
    import report_from_task as base      # type: ignore
    from result_source import KIND_RU    # type: ignore

MAX_TABS = 8
MAX_BLOCKS_PER_TAB = 40
MAX_ITEMS = 18
MAX_ROWS = 60
MAX_TEXT = 4000
MAX_QUOTE = 120
MAX_REF_LINE = 300

#: Заголовки, которых в отчёте по результату быть НЕ ДОЛЖНО (тесты и клиент).
FORBIDDEN_TABS = ("Ход работы", "Решения", "Кто чем занят", "Вопросы", "Этапы",
                  "Как делали", "Как делали (сводно)", "Файлы")

#: Разделы самого документа, которые описывают его «служебно», а не по сути.
META_KEYS = ("состав", "содержание", "структура", "из чего состоит", "связи",
             "требовани", "условия", "вопрос", "внимани", "открыт", "цель",
             "о документе", "о чём", "о чем", "назначение", "контекст", "вывод",
             "вариант", "почему", "риск", "что сделано", "кому", "когда", "ответ",
             "что умеет", "как проверить", "что затронуто", "итог", "основание")

#: Маркеры «на что обратить внимание» (требования, риски и интерфейс).
ATTENTION = ("важно", "внимание", "обязательно", "риск", "нужно", "должен", "должна",
             "должны", "только", "нельзя", "запрещ", "не допускается")
#: Строгие маркеры внимания: в обычном абзаце ловим только их (иначе любое
#: «только после оплаты» превращается в «важно»).
ATTENTION_HARD = ("важно", "внимание", "риск", "обязательно", "нельзя", "запрещ",
                  "не допускается", "stop", "публичными") + \
    ("сенсорн", "планшет", "тач", "touch", "мобильн", "телефон")
UI_STRONG = ("сенсорн", "планшет", "кнопк", "экран", "тач", "touch", "мобильн", "телефон")

BRAND_MARKERS = ("бренд", "логотип", "палитр", "шрифт", "написан", "marca", "товарн")
#: Маркеры существенных условий/требований.
REQUIRE = ("должен", "должна", "должны", "обязательн", "требуется", "не менее",
           "не более", "только", "нельзя", "не допускается", "нужно")
#: Строгие требования: без «только»/«нужно» — иначе в список попадает любая
#: хозяйственная оговорка («только по команде владельца») из описания задачи.
REQUIRE_HARD = ("должен", "должна", "должны", "обязательн", "требуется", "не менее",
                "не более", "нельзя", "не допускается", "запрещ")
OPEN_MARKERS = ("не решён", "не решен", "не решено", "не решена", "под вопросом", "todo:",
                "уточнить", "ожидает решения", "ожидает ответа", "остаётся вопрос",
                "остался вопрос", "остался главный вопрос", "остаётся главный вопрос",
                "осталось выяснить", "не сделано", "не согласован", "открытый вопрос",
                "открыт вопрос")

RISK = ("риск", "опасн", "ограничен", "минус", "слабое", "недостат")
#: Риск — только явный раздел или пункт, который начинается со слова «риск».
RISK_START = re.compile(r"^\s*(?:риск|риски|ограничени|опасност|минус)\b", re.I)
#: Вариант — только раздел «Варианты» или пункт, который начинается с этого слова.
VARIANT_START = re.compile(r"^\s*(?:вариант|варианты|альтернатив)\b", re.I)
#: Закрытый вопрос — только явная пометка. «Закрывается 22.12» — не закрытый вопрос.
CLOSED_RE = re.compile(r"(?:\bвопрос\w*[^.]{0,120}\bзакрыт\b|\bзакрыт\w*\s+вопрос\w*|"
                       r"\bрешено\b|\bрешён\b|\bрешен\b|\bготово\b|\[x\])", re.I)
CHECK = ("провер", "шаг", "команд", "нажм", "запуст", "тест", "убедит")
WHO = ("кому", "получател", "адресат", "клиент", "отправ", "исполнител", "заказчик")
WHEN = ("когда", "срок", "дата", "дедлайн", "не позднее", "до ")
TOUCHED = ("файл", "модул", "затрон", "экран", "вкладк", "api", "класс", "функци",
           "кнопк", "настройк")

_HEAD = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_BULLET = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+(.+)$")
_SEP = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?$")
_NUM_REF = re.compile(r"(?:раздел|пункт|п\.|шаг|этап)\s*№?\s*(\d{1,2})", re.I)
_DRIVE = re.compile(r"[A-Za-z]:[\\/][^\s`»)]+")
_DATE = re.compile(r"\b\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?\b|\b\d{4}-\d{2}-\d{2}\b|"
                   r"\b(?:январ|феврал|март|апрел|ма[йя]|июн|июл|август|сентябр|октябр|"
                   r"ноябр|декабр)\w*", re.I)
_WS = re.compile(r"\s+")
_MARKS = re.compile(r"^[#>*\-–—+•\s|]+")
#: Внутренний технический id вида `ns_ddf91e2a` — не содержание результата.
_ID_INTERNAL = re.compile(r"\bns_[0-9A-Za-z]{4,}\b")
#: Аббревиатуры, после которых точка не заканчивает предложение («В ред. 15…»).
_ABBREV = ("ред", "т.д", "т.п", "др", "см", "напр", "г", "гг", "ул", "стр", "рис",
           "п", "пп", "ст", "тыс", "млн", "руб", "им", "проф", "др", "напр", "т.е")

#: Заголовок задачи внутри раздела: «**1.0 Название** · S · 🟢». Это не Markdown-
#: заголовок, но смысловая единица результата (состав работ), поэтому её видно.
_TASK_HEAD = re.compile(r"^\*\*\s*(\d{1,2}\.\d{1,2}[a-zа-я]?)\s+([^*]{2,180}?)\s*\*\*\s*(.*)$", re.I)
#: Номер этапа/части в заголовке: «Э1. …», «Этап 2. …», «1. …».
_STAGE_NO = re.compile(r"^\s*(э\s*\d+|\d{1,2})\b", re.I)



# ---------------------------------------------------------------- текст и ссылки
def _clean(value) -> str:
    text = _WS.sub(" ", str(value or "").replace("\x00", " ")).strip()
    text = _MARKS.sub("", text).strip()
    # Жирный шрифт Markdown — оформление, а не содержание: в цитатах и пунктах
    # отчёта он только мешает («локально.** Размещение…»).
    text = text.replace("**", "").strip()
    # Внутренние технические id (ns_…) — не содержание результата: человеку они
    # ничего не говорят, а в пункт отчёта попасть не должны.
    text = _ID_INTERNAL.sub("", text)
    text = re.sub(r"^[\s:;,.–—-]+", "", text)
    return _WS.sub(" ", text).strip()



def _cut(text: str, limit: int) -> str:
    text = _clean(text)
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def _ref(line: int, quote: str) -> dict:
    """Ссылка на место в тексте результата: номер строки и цитата ≤ 120 знаков."""
    return {"line": max(1, int(line or 1)), "quote": _cut(quote, MAX_QUOTE)}


def _line_ref(line: dict) -> dict:
    """Ссылка на строку разбора; у блока кода цитата — его первая строка."""
    return _ref(line.get("line") or 1,
                line.get("ref_text") or line.get("text") or "")


def _has(text: str, words) -> bool:
    low = str(text or "").lower()
    return any(word in low for word in words)


def _where(ref: dict) -> str:
    return "стр. %d" % int(ref.get("line") or 1)


# ---------------------------------------------------------------- разбор текста
def _split_row(text: str) -> list:
    body = text.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    return [_clean(cell) for cell in body.split("|")]


def _is_frontmatter(lines: list, start: int = 0) -> bool:
    """Это YAML-шапка, а не горизонтальная линия в начале документа.

    Ведущий ``---`` съедал документ: любая первая линия ``---`` считалась началом
    frontmatter, и всё до следующего ``---`` пропускалось. Шапкой считаем только
    блок, который действительно похож на YAML: строки вида ``ключ: значение``
    (плюс пустые и продолжения с отступом), и закрывающий ``---`` недалеко.
    """
    if start >= len(lines) or lines[start].strip() != "---":
        return False
    probe = start + 1
    keys = 0
    while probe < len(lines) and probe - start <= 80:
        body = lines[probe]
        stripped = body.strip()
        if stripped in ("---", "..."):
            return keys > 0
        if stripped:
            if not re.match(r"^[A-Za-zА-Яа-я_][\w.-]*\s*:", stripped) and \
                    not body.startswith((" ", "\t")) and not stripped.startswith(("- ", "#")):
                return False
            if re.match(r"^[A-Za-zА-Яа-я_][\w.-]*\s*:", stripped):
                keys += 1
        probe += 1
    return False


def _parse(text: str) -> dict:
    """Markdown → дерево разделов с номерами строк (без модели).

    Узел: ``{title, level, line, own:[{line,kind,text,cells?}], children}``.
    Строки внутри абзаца склеиваются, ссылка — на первую строку абзаца.
    """
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    root = {"title": "", "level": 0, "line": 0, "own": [], "children": []}
    stack = [root]
    index = 0
    # YAML-frontmatter в начале файла — служебная шапка (`title:`, `tags:`), а не
    # содержание результата. Пропускаем её, НЕ сдвигая номера строк: ссылки
    # отчёта должны указывать на настоящие строки файла. Горизонтальная линия
    # `---` без YAML-строк шапкой НЕ считается — документ не теряется.
    if _is_frontmatter(lines, 0):
        probe = 1
        while probe < len(lines) and lines[probe].strip() not in ("---", "..."):
            probe += 1
        if probe < len(lines):
            index = probe + 1
    while index < len(lines):
        raw = lines[index]
        stripped = raw.strip()
        if not stripped:
            index += 1
            continue
        fence = re.match(r"^\s*(```+|~~~+)", raw)
        if fence:
            start = index + 2                     # первая строка ВНУТРИ ограждения
            block = []
            code_lines = []
            index += 1
            while index < len(lines) and not re.match(r"^\s*(```+|~~~+)", lines[index]):
                block.append(lines[index])
                code_lines.append((index + 1, lines[index]))
                index += 1
            index += 1
            first = next((item for item in code_lines if item[1].strip()), None)
            stack[-1]["own"].append({
                "line": first[0] if first else max(1, start - 1),
                "kind": "code",
                "text": _cut("\n".join(block), MAX_TEXT),
                "ref_text": _clean(first[1]) if first else "",
                "code_lines": code_lines,
            })
            continue
        head = _HEAD.match(stripped)
        if head:
            level = len(head.group(1))
            node = {"title": _clean(head.group(2)), "level": level, "line": index + 1,
                    "own": [], "children": []}
            while len(stack) > 1 and stack[-1]["level"] >= level:
                stack.pop()
            stack[-1]["children"].append(node)
            stack.append(node)
            index += 1
            continue
        if stripped.startswith("|") and index + 1 < len(lines) and _SEP.match(lines[index + 1].strip()):
            header = _split_row(stripped)
            index += 2
            while index < len(lines) and lines[index].strip().startswith("|"):
                cells = _split_row(lines[index].strip())
                stack[-1]["own"].append({"line": index + 1, "kind": "row",
                                         "text": _clean(" · ".join(cells)),
                                         "cells": cells, "header": header})
                index += 1
            continue
        task = _TASK_HEAD.match(stripped)
        if task:
            number = _clean(task.group(1))
            title = _clean(task.group(2))
            stack[-1]["own"].append({"line": index + 1, "kind": "task",
                                     "task_no": number, "task_title": _cut(title, 200),
                                     "text": _cut("%s %s" % (number, title), MAX_REF_LINE),
                                     "tail": _clean(task.group(3))})
            index += 1
            continue
        bullet = _BULLET.match(stripped)
        if bullet:
            stack[-1]["own"].append({"line": index + 1, "kind": "bullet",
                                     "text": _clean(bullet.group(1))})
            index += 1
            continue
        start = index + 1
        # Каждая строка — отдельный пункт со своей ссылкой: цитата и номер строки
        # должны указывать ровно туда, откуда взят текст (правило «каждый пункт
        # ссылается на место в результате»).
        stack[-1]["own"].append({"line": start, "kind": "para",
                                 "text": _clean(stripped.lstrip("> ").strip())})
        index += 1
    return root


def _walk(node: dict) -> list:
    """Все узлы дерева по порядку (обход в глубину)."""
    out = [node]
    for child in node.get("children") or []:
        out.extend(_walk(child))
    return out


def _own_lines(node: dict) -> list:
    return [line for line in node.get("own") or [] if line.get("text")]


def _all_lines(node: dict) -> list:
    """Строки узла вместе с подразделами: [(узел, строка)]."""
    out = [(node, line) for line in _own_lines(node)]
    for child in node.get("children") or []:
        out.extend(_all_lines(child))
    return out


def _doc_lines(doc: dict) -> list:
    return _all_lines(doc)


def _heading_ref(node: dict) -> dict:
    return _ref(node.get("line") or 1, node.get("title") or "")


def _is_meta(title: str) -> bool:
    low = _clean(title).lower()
    return any(key in low for key in META_KEYS)


def _strip_number(title: str) -> str:
    return _clean(re.sub(r"^\d{1,2}[.)]\s*", "", _clean(title)))


def _sections(doc: dict) -> list:
    """Разделы верхнего уровня: минимальный уровень заголовков.

    Заголовок ``# Название документа`` — это титул, а не часть результата: если
    он один и у него есть подразделы, частями считаются его дети.
    """
    nodes = [node for node in _walk(doc) if node.get("level")]
    if not nodes:
        return []
    first_level = [node for node in nodes if int(node.get("level") or 1) == 1]
    if len(first_level) == 1 and (first_level[0].get("children") or []) and first_level[0] is nodes[0]:
        nodes = nodes[1:]
    if not nodes:
        return []
    top = min(int(node.get("level") or 1) for node in nodes)
    return [node for node in nodes if int(node.get("level") or 1) == top]


def _parts(doc: dict) -> list:
    """Смысловые части документа: разделы «по сути», без служебных заголовков."""
    sections = _sections(doc)
    # Если в документе есть раздел-перечень частей («Задачи», «Этапы», «Состав»,
    # «Модули», «Структура») с подразделами — частями считаются его подразделы,
    # а не служебные разделы («Что делать», «Правила», «Как вести прогресс»).
    for node in _walk(doc):
        title = _clean(node.get("title") or "").lower()
        if not any(key in title for key in ("задачи", "этапы", "состав", "структура",
                                            "модули", "разделы", "части")):
            continue
        inner = [child for child in node.get("children") or [] if _own_lines(child)]
        if 2 <= len(inner) <= 16:
            return inner
    parts = [node for node in sections if not _is_meta(node["title"]) and _own_lines(node)]
    if len(parts) >= 2:
        return parts
    # Второй шанс: подразделы «Состав»/«Структура» — это и есть части.
    for node in _walk(doc):
        if _is_meta(node.get("title") or "") and len(node.get("children") or []) >= 2:
            inner = [child for child in node["children"] if _own_lines(child)]
            if len(inner) >= 2:
                return inner
    if parts:
        return parts
    return [node for node in _walk(doc) if node.get("level") and _own_lines(node)][:12]


def _sentences(text: str) -> list:
    """Предложения без обрыва на сокращениях: «В ред. 15…» — одно предложение."""
    out, start = [], 0
    for match in re.finditer(r"[.!?]\s+", str(text or "")):
        stop = match.start()
        tail = str(text or "")[max(0, stop - 7):stop + 1].lower()
        if any(tail.endswith(abbr + ".") for abbr in _ABBREV):
            continue
        piece = str(text or "")[start:stop + 1].strip()
        if piece:
            out.append(piece)
        start = match.end()
    rest = str(text or "")[start:].strip()
    if rest:
        out.append(rest)
    return out


def _first_sentence(node: dict, limit: int = 200) -> str:
    """Первая содержательная фраза раздела; обрыв на «ред.» не считается концом."""
    for line in _own_lines(node):
        text = line.get("text") or ""
        if line.get("kind") not in ("para", "bullet"):
            continue
        parts = _sentences(text)
        if not parts:
            return ""
        phrase = parts[0]
        index = 1
        while len(phrase) < 12 and index < len(parts):   # «В ред.» — не фраза
            phrase = (phrase + " " + parts[index]).strip()
            index += 1
        return _cut(phrase, limit)
    return ""


# ---------------------------------------------------------------- блоки
def _heading(blocks: list, title: str, ref: dict, level: int = 2) -> None:
    if len(blocks) >= MAX_BLOCKS_PER_TAB:
        return
    blocks.append({"type": "heading", "text": title, "level": level, "source_ref": ref})


def _text_block(blocks: list, md: str, ref: dict) -> None:
    body = str(md or "").strip()
    if not body or len(blocks) >= MAX_BLOCKS_PER_TAB:
        return
    blocks.append({"type": "text", "md": body[:MAX_TEXT], "source_ref": ref})


def _table(blocks: list, title: str, columns: list, rows: list, ref: dict) -> None:
    rows = [row for row in rows if row.get("source_ref")]
    if not rows or len(blocks) >= MAX_BLOCKS_PER_TAB:
        return
    block = {"type": "table", "columns": columns, "rows": rows[:MAX_ROWS],
             "source_ref": ref}
    if title:
        block["title"] = title
    blocks.append(block)


def _checklist(blocks: list, items: list, ref: dict, done: bool = False) -> None:
    items = [item for item in items if item.get("source_ref") and item.get("text")]
    if not items or len(blocks) >= MAX_BLOCKS_PER_TAB:
        return
    for item in items:
        item.setdefault("done", done)
    blocks.append({"type": "checklist", "items": items[:MAX_ITEMS], "source_ref": ref})


def _link_rows(rows: list) -> list:
    return [{"item": row["text"], "where": _where(row["source_ref"]),
             "source_ref": row["source_ref"]} for row in rows if row.get("source_ref")]


# ---------------------------------------------------------------- сбор частей
def _collect(doc: dict, words) -> list:
    """Строки документа с маркерами ``words``: [{'text','source_ref'}]."""
    out, seen = [], set()
    for _node, line in _doc_lines(doc):
        text = line.get("text") or ""
        if not _has(text, words):
            continue
        key = text.lower()[:120]
        if key in seen:
            continue
        seen.add(key)
        out.append({"text": _cut(text, MAX_REF_LINE), "source_ref": _line_ref(line)})
    return out


def _section_lines(doc: dict, keys, kinds=None) -> list:
    """Строки (сначала списки) из разделов, чьё название содержит ``keys``."""
    out, seen = [], set()
    for node in _walk(doc):
        title = (node.get("title") or "").lower()
        if not any(key in title for key in keys):
            continue
        lines = sorted(_own_lines(node), key=lambda item: item.get("kind") != "bullet")
        for line in lines:
            if kinds and line.get("kind") not in kinds:
                continue
            text = line.get("text") or ""
            key = text.lower()[:120]
            if not text or key in seen:
                continue
            seen.add(key)
            out.append({"text": _cut(text, MAX_REF_LINE),
                        "source_ref": _line_ref(line)})
    return out


def _merge(*groups) -> list:
    out, seen = [], set()
    for group in groups:
        for item in group or []:
            key = (item.get("text") or "").lower()[:120]
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(item)
    return out


# ---------------------------------------------------------------- документ
def _attention_reason(text: str) -> str:
    """Почему строка попала в «обратить внимание» — по словам, которые в ней ЕСТЬ."""
    low = text.lower()
    if _has(text, BRAND_MARKERS):
        return "бренд и тексты"
    if _has(text, UI_STRONG):
        return "интерфейс и сенсорное использование"
    if _has(text, ("риск", "опасн", "ограничен")):
        return "риск"
    if _has(text, ("важно", "внимание")):
        return "сказано «важно»"
    if "stop" in low:
        return "требование остановиться и спросить"   # слово STOP, а не «важно»
    return "требование"


def _attention(doc: dict) -> list:
    """Строки, на которые надо обратить внимание: важное, риски, требования, интерфейс."""
    out, seen = [], set()
    for _node, line in _doc_lines(doc):
        text = line.get("text") or ""
        low = text.lower()
        if low.startswith(("сделать:", "приёмка:", "проверка:")):
            continue
        if re.match(r"^\d{1,2}\.\d{1,2}[a-zа-я]?\b", low):
            continue
        if not _has(text, ATTENTION_HARD):
            continue
        key = low[:120]
        if key in seen:
            continue
        seen.add(key)
        out.append({"text": _cut(text, MAX_REF_LINE), "source_ref": _line_ref(line)})
        if len(out) >= MAX_ITEMS:
            break
    return _merge(_section_lines(doc, ("внимани",), kinds=("bullet", "para")), out)


def _stage_key(title: str) -> str:
    """Ключ этапа: «Э1. Сохранность» и «Э1» → ``э1``, «1. Витрина» → ``1``."""
    match = _STAGE_NO.match(_clean(title).lower())
    if not match:
        return ""
    return re.sub(r"\s+", "", match.group(1))


def _criteria(doc: dict) -> dict:
    """«Готово, когда» из таблицы порядка работ: ``{э1: критерий}``.

    Берём только таблицу, у которой в шапке есть этап/часть и готово/критерий:
    это настоящий критерий результата этапа, а не пересказ хода работы.
    """
    out: dict = {}
    for node in _walk(doc):
        title = _clean(node.get("title") or "").lower()
        if not any(key in title for key in ("порядок", "этапы", "план", "график")):
            continue
        for line in _own_lines(node):
            if line.get("kind") != "row":
                continue
            header = [str(cell).lower() for cell in line.get("header") or []]
            if not any(("этап" in cell or "часть" in cell) for cell in header):
                continue
            if not any(("готов" in cell or "критери" in cell) for cell in header):
                continue
            cells = line.get("cells") or []
            if len(cells) < 2:
                continue
            key = _stage_key(cells[0])
            if key and key not in out:
                out[key] = _cut(cells[1], 300)
    return out


def _part_rows(parts: list, doc: dict) -> tuple:
    """Строки «Состава»: часть, о чём/готово когда, что включает, где."""
    criteria = _criteria(doc)
    rows, has_criteria = [], False
    for node in parts:
        key = _stage_key(node.get("title") or "")
        criterion = criteria.get(key, "")
        tasks = [line for line in _own_lines(node) if line.get("kind") == "task"]
        summary = _first_sentence(node)
        if criterion:
            about, has_criteria = criterion, True
        elif summary:
            about = summary
        elif tasks:
            about = "Задач: %d" % len(tasks)
        else:
            about = "—"
        includes = "включает: " + ", ".join(_strip_number(c["title"])
                                            for c in node.get("children") or []) \
            if node.get("children") else ""
        if not includes and tasks:
            numbers = [str(task.get("task_no") or "") for task in tasks]
            shown = ", ".join(number for number in numbers[:8] if number)
            if len(numbers) > 8:
                shown += "…"
            includes = "Задач %d: %s" % (len(tasks), shown)
        rows.append({"part": _cut(_strip_number(node["title"]), 160) or "Часть",
                     "about": about or "—",
                     "includes": _cut(includes, 200) or "—",
                     "where": "стр. %d" % int(node["line"] or 1),
                     "source_ref": _heading_ref(node)})
    return rows, has_criteria


def _task_stage_map(parts: list) -> dict:
    """Номер задачи → индекс её этапа/части: ``{'1.0': 0, '2.3': 1, …}``."""
    out: dict = {}
    for index, part in enumerate(parts):
        for line in _own_lines(part):
            if line.get("kind") != "task":
                continue
            number = str(line.get("task_no") or "").strip()
            if number and number not in out:
                out[number] = index
    return out


_ARROW = re.compile(r"►|→|⟶|➜|➔|->|=>")
_STAGE_IN_TEXT = re.compile(r"(?:^|[^\w])э\s*(\d+)", re.I)
#: Явные словесные маркеры зависимости. «Параллельно» и «или» — НЕ рёбра.
DEP_WORDS = (("зависит от", "dep"), ("зависит", "dep"), ("после", "dep"),
             ("требует", "dep"), ("блокирует", "block"), ("из этого следует", "flow"))


def _order_edges(doc: dict, parts: list) -> list:
    """Рёбра «порядок» — ТОЛЬКО по стрелкам на конкретной строке схемы.

    Раньше все номера этапов из блока кода сваливались в один линейный список, и
    ветка «Э6 параллельно Э4–Э5» превращалась в шаг «Э8 → Э6». Теперь каждая
    строка схемы разбирается отдельно: ребро — только между соседними сегментами
    явной стрелки; строки со словом «параллельно» (и «или») рёбер не дают.
    """
    out: list = []
    keys = [_stage_key(part.get("title") or "") for part in parts]
    for node in _walk(doc):
        title = _clean(node.get("title") or "").lower()
        if not any(key in title for key in ("порядок", "этапы", "план", "график")):
            continue
        for line in _own_lines(node):
            if line.get("kind") != "code":
                continue
            for lineno, raw in line.get("code_lines") or [(line.get("line"), line.get("text"))]:
                text = str(raw or "")
                low = text.lower()
                if "параллельно" in low or " или " in low:
                    continue                     # ветка/альтернатива — не шаг
                segments = _ARROW.split(text)
                if len(segments) < 2:
                    continue
                left = [k for k in _STAGE_IN_TEXT.findall(segments[0])]
                left_key = ("э" + left[-1]) if left else ""
                for segment in segments[1:]:
                    found = [k for k in _STAGE_IN_TEXT.findall(segment)]
                    if not found:
                        continue
                    right_key = "э" + found[0]
                    if left_key in keys and right_key in keys and left_key != right_key:
                        out.append((keys.index(left_key), keys.index(right_key),
                                    {"line": lineno, "text": text},
                                    "порядок: %s → %s" % (left_key.upper(), right_key.upper())))
                    left_key = "э" + found[-1]
    return out


def _marker_edges(doc: dict, parts: list) -> list:
    """Рёбра по явным словам: «зависит от», «после», «требует», «блокирует»."""
    out: list = []
    keys = [_stage_key(part.get("title") or "") for part in parts]
    for _node, line in _doc_lines(doc):
        if line.get("kind") == "code":
            continue
        text = line.get("text") or ""
        low = text.lower()
        if "параллельно" in low or " или " in low:
            continue
        if not any(word in low for word, _kind in DEP_WORDS):
            continue
        for word, kind in DEP_WORDS:
            pos = low.find(word)
            if pos < 0:
                continue
            before = [("э" + k) for k in _STAGE_IN_TEXT.findall(text[:pos])]
            after = [("э" + k) for k in _STAGE_IN_TEXT.findall(text[pos + len(word):])]
            if not before or not after:
                continue
            frm, to = ("э" + after[0]), ("э" + before[-1])
            if kind == "block":
                frm, to = to, frm
            if frm in keys and to in keys and frm != to:
                out.append((keys.index(frm), keys.index(to), line,
                            "%s: %s → %s" % (word, frm.upper(), to.upper())))
            break
    return out



def _dependency_edges(parts: list) -> list:
    """Зависимости задач: «после 1.1, 1.2» / «до 1.3» → связи этапов."""
    out: list = []
    task_stage = _task_stage_map(parts)
    for index, part in enumerate(parts):
        for line in _own_lines(part):
            if line.get("kind") != "task":
                continue
            text = "%s %s" % (line.get("tail") or "", line.get("text") or "")
            number = str(line.get("task_no") or "")
            for match in re.finditer(r"(?:после|зависит от|после выполнения|только после)\s+"
                                     r"([0-9][0-9.,\s]*)", text, re.I):
                for dep_no in re.findall(r"\d{1,2}\.\d{1,2}[a-zа-я]?", match.group(1)):
                    dep = task_stage.get(dep_no)
                    if dep is not None and dep != index:
                        out.append((dep, index, line,
                                    "задача %s после %s" % (number, dep_no)))
            for match in re.finditer(r"(?:^|\s)до\s+([0-9][0-9.,\s]*)", text, re.I):
                for dep_no in re.findall(r"\d{1,2}\.\d{1,2}[a-zа-я]?", match.group(1)):
                    dep = task_stage.get(dep_no)
                    if dep is not None and dep != index:
                        out.append((index, dep, line,
                                    "задача %s до %s" % (number, dep_no)))
    return out


def _relations(doc: dict, parts: list) -> list:
    """Связи «что из чего следует»: порядок, зависимости, ссылки, состав."""
    rows, seen = [], set()

    def add(link: str, between: str, line: int, quote: str, frm=None, to=None) -> None:
        key = (link.lower()[:100], int(line or 0))
        if key in seen or len(rows) >= 24:
            return
        seen.add(key)
        rows.append({"link": _cut(link, 220), "between": _cut(between, 160),
                     "where": "стр. %d" % int(line or 1), "from": frm, "to": to,
                     "source_ref": _ref(line, quote)})

    by_number = {index + 1: node for index, node in enumerate(parts)}
    for part in parts:
        for _node, line in _all_lines(part):
            text = line.get("text") or ""
            for match in _NUM_REF.finditer(text):
                target = by_number.get(int(match.group(1)))
                if not target or target is part:
                    continue
                add(text, "«%s» и «%s»" % (_strip_number(target["title"]),
                                          _strip_number(part["title"])),
                    line["line"], text, frm=parts.index(target), to=parts.index(part))
    # Порядок этапов и зависимости задач — настоящие связи «что из чего следует».
    for frm, to, line, label in (_order_edges(doc, parts) + _marker_edges(doc, parts)
                                 + _dependency_edges(parts)):
        add(label, "«%s» → «%s»" % (_strip_number(parts[frm]["title"]),
                                    _strip_number(parts[to]["title"])),
            line["line"], line.get("ref_text") or line.get("text") or label, frm=frm, to=to)
    # Явные упоминания: только название другой части в кавычках. Простое слово
    # «Задачи» в глубине раздела связью не считается — иначе в таблицу попадает
    # шум, где связь есть, а содержание строки о другом.
    for part in parts:
        for _node, line in _all_lines(part):
            text = line.get("text") or ""
            for quote in re.findall(r"«([^»]{3,80})»", text):
                for index, other in enumerate(parts):
                    if other is part or index == parts.index(part):
                        continue
                    token = _strip_number(other["title"]).lower()
                    if len(token) < 4:
                        continue
                    if token in quote.lower():
                        add("«%s» упоминает «%s»" % (_strip_number(part["title"]),
                                                     _strip_number(other["title"])),
                            "«%s» → «%s»" % (_strip_number(other["title"]),
                                             _strip_number(part["title"])),
                            line["line"], text, frm=index, to=parts.index(part))
    # Отдельный раздел «Связи»: явные связи между частями (номера и названия).
    for node in _walk(doc):
        title = (node.get("title") or "").lower()
        if not any(key in title for key in ("связи", "зависимост", "влияни")):
            continue
        for line in _own_lines(node):
            text = line.get("text") or ""
            low = text.lower()
            targets: list = []
            for match in _NUM_REF.finditer(text):
                target = by_number.get(int(match.group(1)))
                if target is not None and target not in targets:
                    targets.append(target)
            for part in parts:
                token = _strip_number(part["title"]).lower()
                if len(token) >= 4 and token in low and part not in targets:
                    targets.append(part)
            if len(targets) < 2:
                # Автор явно написал связь, но назвал часть, которой нет среди
                # смысловых частей (например, «раздел 4» — служебный раздел).
                # Показываем его формулировку честно, без выдуманной второй части.
                if targets or _has(text, ("завис", "включ", "использ", "связ", "относ",
                                          "→", "←", "опира")):
                    between = ("«%s» и связанная часть" % _strip_number(targets[0]["title"])
                               if targets else "связь в тексте")
                    add(text, between, line["line"], text,
                        frm=parts.index(targets[0]) if targets else None, to=None)
                continue
            first, second = targets[0], targets[1]
            # «A использует B» / «A опирается на B»: следует B → A (что из чего).
            dependent = _has(text, ("использу", "опира", "зависи", "основ", "включа",
                                    "берёт", "берет", "вытека"))
            frm, to = ((parts.index(second), parts.index(first)) if dependent
                       else (parts.index(first), parts.index(second)))
            add(text, "«%s» → «%s»" % (_strip_number(parts[to]["title"]),
                                       _strip_number(parts[frm]["title"])),
                line["line"], text, frm=frm, to=to)
    # Состав: часть включает подразделы.
    for part in parts:
        for child in part.get("children") or []:
            add("«%s» включает «%s»" % (_strip_number(part["title"]), _strip_number(child["title"])),
                "«%s» → «%s»" % (_strip_number(part["title"]), _strip_number(child["title"])),
                child.get("line") or part.get("line") or 1, child.get("title") or "",
                frm=parts.index(part), to=None)
    return rows


def _graph(parts: list, rows: list, ref: dict) -> dict | None:
    """Схема связей через существующий блок reportkit ``graph`` (если связей ≥ 2)."""
    nodes, index = [], {}
    for part in parts[:20]:
        node_id = "p%d" % (len(nodes) + 1)
        index[parts.index(part)] = node_id
        nodes.append({"id": node_id, "label": _cut(_strip_number(part["title"]), 60)})
    edges = []
    seen: set = set()
    for row in rows:
        frm, to = row.get("from"), row.get("to")
        if frm is None or to is None or frm == to:
            continue
        if frm not in index or to not in index:
            continue
        if (frm, to) in seen:
            continue                         # одно ребро — одна линия схемы, без дублей
        seen.add((frm, to))
        edges.append({"from": index[frm], "to": index[to],
                      "label": _cut(row.get("between") or "", 40), "kind": "solid"})
    if len(nodes) < 2 or len(edges) < 2:
        return None
    return {"type": "graph", "title": "Что из чего следует", "layout": "layered",
            "direction": "LR", "nodes": nodes, "edges": edges[:60], "source_ref": ref}


def _goals(doc: dict) -> list:
    """Цели: явный раздел «Цель/Назначение» или предложения со словом «цель»."""
    out, seen = [], set()

    def push(text: str, line: dict) -> None:
        body = _cut(text, MAX_REF_LINE)
        key = body.lower()[:120]
        if not body or key in seen:
            return
        seen.add(key)
        out.append({"text": body, "source_ref": _ref(line["line"], text)})

    for node in _walk(doc):
        title = _clean(node.get("title") or "").lower()
        if not any(key in title for key in ("цель", "назначен")):
            continue
        for line in _own_lines(node):
            if line.get("kind") in ("bullet", "para"):
                push(line.get("text") or "", line)
    if not out:
        for _node, line in _doc_lines(doc)[:40]:
            if line.get("kind") not in ("bullet", "para"):
                continue
            for sentence in re.split(r"(?<=[.!?])\s+", line.get("text") or ""):
                if "цель" in sentence.lower() and len(sentence) > 15:
                    push(sentence, line)
    return out


def _owner_rows(doc: dict) -> list:
    """Строки таблицы «Что нужно от владельца» — настоящие открытые зависимости."""
    out, seen = [], set()
    for node in _walk(doc):
        for line in _own_lines(node):
            if line.get("kind") != "row":
                continue
            header = " ".join(str(cell) for cell in line.get("header") or []).lower()
            if "владельц" not in header and not ("нужно" in header and "кого" in header):
                continue
            cells = [cell for cell in line.get("cells") or [] if cell]
            if not cells:
                continue
            text = " · ".join(cells)
            key = text.lower()[:120]
            if key in seen:
                continue
            seen.add(key)
            out.append({"text": _cut(text, MAX_REF_LINE),
                        "source_ref": _line_ref(line)})
    return out


def _requirements(doc: dict) -> list:
    """Существенные условия: разделы правил/требований + строгие маркеры."""
    scoped = _section_lines(doc, ("требовани", "условия", "правила", "ограничени",
                                  "запрет", "что делать"), kinds=("bullet", "para"))
    owners = {item["text"] for item in _owner_rows(doc)}
    scoped = [item for item in scoped
              if item["text"] not in owners
              and not item["text"].lower().startswith(("всего ", "номера ", "что нужно от владельца"))]
    extra = []
    for item in _collect(doc, REQUIRE_HARD):
        text = (item.get("text") or "").strip().lower()
        if text.startswith(("сделать:", "приёмка:", "проверка:")):
            continue
        extra.append(item)
    return _merge(scoped, extra)[:MAX_ITEMS]


def _still_open(text: str) -> bool:
    """В строке сказано, что вопрос ещё открыт (тогда закрытым её не помечаем)."""
    low = str(text or "").lower()
    return ("открыт" in low or _has(text, OPEN_MARKERS)
            or bool(re.search(r"оста(?:лся|ётся|ется|лись|лось)\s+(?:главный\s+)?вопрос",
                              low)))


def _closed_items(doc: dict) -> list:
    """Закрытые вопросы — только с явной пометкой «решено/готово/[x]/вопрос закрыт».

    Раньше закрытым считался любой раздел со словом «вопрос»: открытые вопросы
    попадали в «Какие вопросы закрывает» с галочкой, а тот же пункт — в «Что
    открыто». Открытый вопрос закрытым не помечаем никогда.
    """
    out, seen = [], set()

    def push(line: dict, text: str) -> None:
        key = text.lower()[:120]
        if not text or key in seen:
            return
        seen.add(key)
        out.append({"text": _cut(text, MAX_REF_LINE), "source_ref": _line_ref(line)})

    for node in _walk(doc):
        title = _clean(node.get("title") or "").lower()
        if "открыт" in title:
            continue                     # «Открытые вопросы» — это НЕ закрытые
        if not ("закрывает" in title or "закрытые вопросы" in title
                or "ответы на вопросы" in title):
            continue
        for line in _own_lines(node):
            if line.get("kind") not in ("bullet", "para"):
                continue
            text = line.get("text") or ""
            if _still_open(text):
                continue
            # Вопрос без явной пометки закрытым не считаем даже в разделе
            # «Какие вопросы закрывает»: галочка — только у «решено/готово/[x]».
            if text.strip().endswith("?") and not CLOSED_RE.search(text):
                continue
            push(line, text)
    for _node, line in _doc_lines(doc):
        if line.get("kind") not in ("bullet", "para"):
            continue
        text = line.get("text") or ""
        if not CLOSED_RE.search(text) or _still_open(text):
            continue
        push(line, text)
    return out


def _open_items(doc: dict) -> list:
    """Что открыто: явный раздел, таблица «нужно от владельца», строгие маркеры."""
    explicit = _section_lines(doc, ("что открыто", "открытые вопросы", "открыт вопрос",
                                    "осталось", "нужно от владельца", "нужно от вас"),
                              kinds=("bullet", "para"))
    merged = _merge(explicit, _owner_rows(doc), _collect(doc, OPEN_MARKERS))
    return [item for item in merged
            if not (CLOSED_RE.search(item.get("text") or "")
                    and not _still_open(item.get("text") or ""))][:MAX_ITEMS]


def _document(doc: dict, parts: list) -> list:
    tabs: list = []

    # 1. О чём и цели.
    intro = next((line for _n, line in _doc_lines(doc)
                  if line.get("kind") in ("para", "bullet")
                  and len(line.get("text") or "") > 40), None)
    goals = _goals(doc)
    blocks: list = []
    ref = _ref(intro["line"], intro["text"]) if intro else _heading_ref(doc if doc.get("children") else parts[0])
    if intro:
        _text_block(blocks, "**О чём.** " + _cut(intro["text"], 900), ref)
    goal_rows = []
    for item in goals[:8]:
        if intro and item["text"] == _cut(intro["text"], MAX_REF_LINE):
            continue
        goal_rows.append(item)
    if goal_rows:
        _heading(blocks, "Цели", ref, level=3)
        _checklist(blocks, goal_rows, ref)
    if blocks:
        tabs.append(("О чём и цели", ref, blocks))

    # 2. Состав.
    rows, has_criteria = _part_rows(parts, doc)
    if rows:
        blocks = []
        _table(blocks, "", [{"key": "part", "label": "Часть"},
                            {"key": "about", "label": "Готово, когда" if has_criteria else "О чём"},
                            {"key": "includes", "label": "Что включает"},
                            {"key": "where", "label": "Где"}], rows,
               _heading_ref(parts[0]))
        tabs.append(("Состав", _heading_ref(parts[0]), blocks))

    # 3. Связи.
    relations = _relations(doc, parts)
    blocks = []
    if relations:
        _table(blocks, "Что из чего следует", [
            {"key": "link", "label": "Связь"},
            {"key": "between", "label": "Между частями"},
            {"key": "where", "label": "Где"}], relations, relations[0]["source_ref"])
        graph = _graph(parts, relations, relations[0]["source_ref"])
        if graph:
            blocks.append(graph)
    tabs.append(("Связи", _heading_ref(parts[0]) if parts else _ref(1, ""), blocks))

    # 4. Требования (существенные условия).
    required = _requirements(doc)
    blocks = []
    if required:
        _checklist(blocks, required[:MAX_ITEMS], required[0]["source_ref"])
    tabs.append(("Существенные условия и требования",
                 required[0]["source_ref"] if required else _heading_ref(parts[0]), blocks))

    # 5. Какие вопросы закрывает (только явно закрытые; открытые — во вкладке «Что открыто»).
    closed = _closed_items(doc)
    blocks = []
    if closed:
        _checklist(blocks, closed[:MAX_ITEMS], closed[0]["source_ref"], done=True)
    tabs.append(("Какие вопросы закрывает",
                 closed[0]["source_ref"] if closed else _heading_ref(parts[0]), blocks))

    # 6. На что обратить внимание.
    attention = _attention(doc)
    rows = [{"what": item["text"], "why": _attention_reason(item["text"]),
             "where": _where(item["source_ref"]), "source_ref": item["source_ref"]}
            for item in attention[:MAX_ITEMS]]
    blocks = []
    if rows:
        _table(blocks, "", [{"key": "what", "label": "На что обратить внимание"},
                            {"key": "why", "label": "Почему"},
                            {"key": "where", "label": "Где"}], rows, rows[0]["source_ref"])
    tabs.append(("На что обратить внимание",
                 rows[0]["source_ref"] if rows else _heading_ref(parts[0]), blocks))

    # 7. Что открыто.
    opened = _open_items(doc)
    blocks = []
    if opened:
        _checklist(blocks, opened[:MAX_ITEMS], opened[0]["source_ref"])
    tabs.append(("Что открыто", opened[0]["source_ref"] if opened else _heading_ref(parts[0]), blocks))
    return [tab for tab in tabs if tab[2]]


# ---------------------------------------------------------------- ответ
def _variants(doc: dict) -> list:
    """Варианты — только раздел «Варианты/Альтернативы» или пункт, начатый с этого слова.

    Раньше подходила любая строка со словом «вариант»: на живой задаче в таблицу
    попала фраза «в свод больше не входят решения … и про вариант А». Это не
    вариант. Нет явной опоры — вкладки нет.
    """
    rows, seen = [], set()

    def push(line: dict, text: str) -> None:
        key = text.lower()[:120]
        if not text or key in seen:
            return
        seen.add(key)
        name, _sep, rest = text.partition("—")
        if not rest:
            name, _sep, rest = text.partition(":")
        rows.append({"variant": _cut(name or text, 160),
                     "what": _cut(rest.strip() or "—", 300),
                     "where": "стр. %d" % int(line["line"]),
                     "source_ref": _line_ref(line)})

    for node in _walk(doc):
        title = _clean(node.get("title") or "").lower()
        if not VARIANT_START.match(_strip_number(title)):
            continue
        for line in _own_lines(node):
            if line.get("kind") not in ("bullet", "para"):
                continue
            push(line, line.get("text") or "")
    for _node, line in _doc_lines(doc):
        if line.get("kind") not in ("bullet", "para"):
            continue
        text = _clean(line.get("text") or "")
        if VARIANT_START.match(text):
            push(line, text)
    return rows[:12]


def _answer(doc: dict, parts: list) -> list:
    tabs: list = []
    intro = next((line for _n, line in _doc_lines(doc)
                  if line.get("kind") == "para" and len(line.get("text") or "") > 40), None)
    conclusion = _merge(
        [{"text": _cut(intro["text"], MAX_REF_LINE), "source_ref": _ref(intro["line"], intro["text"])}]
        if intro else [],
        _collect(doc, ("вывод", "итак", "значит", "рекоменд", "ответ —", "ответ:")))
    blocks = []
    if conclusion:
        _text_block(blocks, "**Вывод.** " + conclusion[0]["text"], conclusion[0]["source_ref"])
        if len(conclusion) > 1:
            _checklist(blocks, conclusion[1:8], conclusion[0]["source_ref"])
    tabs.append(("Вывод", conclusion[0]["source_ref"] if conclusion else _ref(1, ""), blocks))

    variants = _variants(doc)
    blocks = []
    if variants:
        _table(blocks, "Варианты", [{"key": "variant", "label": "Вариант"},
                                    {"key": "what", "label": "Что даёт"},
                                    {"key": "where", "label": "Где"}],
               variants, variants[0]["source_ref"])
    tabs.append(("Варианты и сравнение",
                 variants[0]["source_ref"] if variants else _ref(1, ""), blocks))

    why = []
    seen_why = set()
    for node in _walk(doc):
        title = _clean(node.get("title") or "").lower()
        head = _strip_number(title)
        if not (head.startswith(("почему", "обоснован", "выбор", "причин"))
                or "почему выбран" in head):
            continue
        for line in _own_lines(node):
            text = _clean(line.get("text") or "")
            if line.get("kind") not in ("bullet", "para") or not text or text.lower() in seen_why:
                continue
            seen_why.add(text.lower())
            why.append({"text": _cut(text, MAX_REF_LINE), "source_ref": _line_ref(line)})
    if not why:
        for _node, line in _doc_lines(doc):
            text = _clean(line.get("text") or "")
            if line.get("kind") not in ("bullet", "para"):
                continue
            if not text.lower().startswith(("потому что", "выбран", "причина", "обоснован")):
                continue
            if text.lower() in seen_why:
                continue
            seen_why.add(text.lower())
            why.append({"text": _cut(text, MAX_REF_LINE), "source_ref": _line_ref(line)})
    blocks = []
    if why:
        _checklist(blocks, why[:MAX_ITEMS], why[0]["source_ref"], done=True)
    tabs.append(("Почему выбран", why[0]["source_ref"] if why else _ref(1, ""), blocks))

    risks = []
    seen = set()
    for node in _walk(doc):
        title = _clean(node.get("title") or "").lower()
        if not (_strip_number(title).startswith(("риск", "ограничени", "опасност"))
                or "риски" in title):
            continue
        for line in _own_lines(node):
            text = _clean(line.get("text") or "")
            if line.get("kind") not in ("bullet", "para") or not text or text.lower() in seen:
                continue
            seen.add(text.lower())
            risks.append({"text": _cut(text, MAX_REF_LINE), "source_ref": _line_ref(line)})
    for _node, line in _doc_lines(doc):
        text = _clean(line.get("text") or "")
        if line.get("kind") not in ("bullet", "para") or not RISK_START.match(text):
            continue                       # «правовые риски» в описании роли — не риск
        if text.lower() in seen:
            continue
        seen.add(text.lower())
        risks.append({"text": _cut(text, MAX_REF_LINE), "source_ref": _line_ref(line)})
    blocks = []
    if risks:
        _checklist(blocks, risks[:MAX_ITEMS], risks[0]["source_ref"])
    tabs.append(("Риски", risks[0]["source_ref"] if risks else _ref(1, ""), blocks))
    return [tab for tab in tabs if tab[2]]


# ---------------------------------------------------------------- изменения
def _changes(doc: dict, parts: list) -> list:
    tabs: list = []
    blocks = []
    done: list = []
    for part in parts:
        for line in _own_lines(part):
            if line.get("kind") in ("bullet", "para"):
                done.append({"text": _cut(line["text"], MAX_REF_LINE),
                             "source_ref": _ref(line["line"], line["text"])})
            if len(done) >= MAX_ITEMS:
                break
    if done:
        _table(blocks, "Что изменилось", [{"key": "item", "label": "Что умеет"},
                                          {"key": "where", "label": "Где"}],
               _link_rows(done), done[0]["source_ref"])
    tabs.append(("Что умеет", done[0]["source_ref"] if done else _ref(1, ""), blocks))

    check = _merge(_section_lines(doc, ("как проверить", "проверка")), _collect(doc, CHECK))
    blocks = []
    if check:
        _checklist(blocks, check[:MAX_ITEMS], check[0]["source_ref"])
    tabs.append(("Как проверить", check[0]["source_ref"] if check else _ref(1, ""), blocks))

    touched = _merge(_section_lines(doc, ("что затронуто", "затронуто")),
                     _collect(doc, TOUCHED),
                     [{"text": _cut(match.group(0), MAX_REF_LINE),
                       "source_ref": _ref(line["line"], match.group(0))}
                      for _n, line in _doc_lines(doc)
                      for match in _DRIVE.finditer(line.get("text") or "")])
    blocks = []
    if touched:
        _table(blocks, "Что затронуто", [{"key": "item", "label": "Что затронуто"},
                                         {"key": "where", "label": "Где"}],
               _link_rows(touched[:MAX_ITEMS]), touched[0]["source_ref"])
    tabs.append(("Что затронуто", touched[0]["source_ref"] if touched else _ref(1, ""), blocks))
    return [tab for tab in tabs if tab[2]]


# ---------------------------------------------------------------- действие
def _action(doc: dict, parts: list) -> list:
    tabs: list = []
    blocks = []
    done: list = []
    for part in parts:
        for line in _own_lines(part)[:6]:
            if line.get("kind") in ("bullet", "para"):
                done.append({"text": _cut(line["text"], MAX_REF_LINE),
                             "source_ref": _ref(line["line"], line["text"])})
    if done:
        _text_block(blocks, "\n".join("- " + item["text"] for item in done[:8]),
                    done[0]["source_ref"])
    tabs.append(("Что сделано", done[0]["source_ref"] if done else _ref(1, ""), blocks))

    for title, words, keys in (("Кому", WHO, ("кому",)), ("Когда", WHEN, ("когда", "срок")),
                               ("Ответ", ("ответ", "ответил", "результат", "итог"),
                                ("ответ",))):
        found = _merge(_section_lines(doc, keys), _collect(doc, words))
        blocks = []
        if found:
            _checklist(blocks, found[:MAX_ITEMS], found[0]["source_ref"], done=True)
        tabs.append((title, found[0]["source_ref"] if found else _ref(1, ""), blocks))
    return [tab for tab in tabs if tab[2]]


# ---------------------------------------------------------------- общий резерв
def _generic(doc: dict) -> list:
    """Резерв: вкладка на каждый раздел, абзацы и списки — как есть, со ссылками."""
    tabs: list = []
    for node in _sections(doc)[:MAX_TABS]:
        blocks = []
        for line in _own_lines(node):
            if line.get("kind") == "row":
                continue
            _text_block(blocks, line["text"], _line_ref(line))
        if blocks:
            tabs.append((_cut(node["title"], 80) or "Часть", _heading_ref(node), blocks))
    if not tabs:
        blocks = []
        for _node, line in _doc_lines(doc)[:MAX_ITEMS]:
            _text_block(blocks, line.get("text") or "", _ref(line["line"], line.get("text") or ""))
        if blocks:
            tabs.append(("Результат", blocks[0]["source_ref"], blocks))
    return tabs


# ---------------------------------------------------------------- сборка
TEMPLATES = {"document": _document, "answer": _answer, "changes": _changes,
             "action": _action}


def build_from_result(resolved: dict) -> dict:
    """Спецификация reportkit по тексту результата. Модели не вызываются.

    ``resolved`` — словарь ``server.result_source.resolve`` (``state='ready'``):
    ``{text, kind, source:{kind,label,path}, hash}``. Пункт без ссылки на строку
    результата в отчёт не попадает; если шаблон вида не дал вкладок — работает
    разбор по разделам текста.
    """
    data = resolved if isinstance(resolved, dict) else {}
    text = str(data.get("text") or "")
    kind = str(data.get("kind") or "")
    source = data.get("source") if isinstance(data.get("source"), dict) else {}
    label = _cut(source.get("label") or "текст результата", 200)
    path = str(source.get("path") or "")
    doc = _parse(text)
    parts = _parts(doc)
    template = TEMPLATES.get(kind) or _document
    if not parts:
        tabs = _generic(doc)             # текст без разделов: разбираем по строкам
    else:
        try:
            tabs = template(doc, parts)
        except Exception:                # noqa: BLE001 — битый текст не роняет отчёт
            tabs = []
    if not tabs:
        tabs = _generic(doc)             # текст без разделов: разбираем по строкам
    elif len(tabs) < 2:
        # Шаблон дал одну вкладку — не выбрасываем её ради общего разбора, но и
        # не теряем остальные разделы результата: добавляем их, без повторов.
        have = {tab[0] for tab in tabs}
        tabs = tabs + [tab for tab in _generic(doc) if tab[0] not in have]
    tabs = [tab for tab in tabs if tab[0] not in FORBIDDEN_TABS][:MAX_TABS]

    title = _cut(doc.get("children")[0]["title"] if doc.get("children") else "", 120)
    title = title or ("Отчёт по результату: " + label)
    first_ref = tabs[0][1] if tabs else _ref(1, "")
    blocks: list = [{
        "type": "callout", "tone": "info", "title": "Построен по: " + label,
        "md": ("Отчёт собран по тексту результата, а не по ходу работы; модели не "
               "вызывались. Если это не тот результат — выберите другой источник, "
               "и отчёт пересоберётся."
               + ("\n\nФайл: `%s`" % path if path else "")),
        "source_ref": first_ref}]
    stats = [{"label": "Частей", "value": len(parts), "tone": "info"},
             {"label": "Ссылок на текст", "value": 0, "tone": "info"}]
    built_tabs = []
    for name, ref, tab_blocks in tabs:
        blocks.append({"type": "heading", "text": name, "level": 2, "source_ref": ref})
        blocks.extend(tab_blocks)
        built_tabs.append({"title": name, "blocks": tab_blocks, "source_ref": ref})
    refs = _count_refs(blocks)
    stats[1]["value"] = refs
    if not parts:
        stats = stats[:1]
    blocks.insert(1, {"type": "stats", "items": stats, "source_ref": first_ref})
    summary = ("Отчёт по результату: %s. Вкладок — %d, ссылок на текст результата — %d."
               % (label, len(built_tabs), refs))
    built_from = {"kind": str(source.get("kind") or ""), "label": label,
                  "path": path, "hash": str(data.get("hash") or ""),
                  "result_kind": kind or "document"}
    # Чистота файла — данные API для клиента: чистый файл или «в файле есть
    # черновые пометки». Так человек видит, по какому файлу собран отчёт.
    clean = data.get("clean", source.get("clean"))
    if isinstance(clean, bool):
        built_from["clean"] = clean
        if not clean:
            built_from["clean_note"] = "в файле есть черновые пометки"
    spec = {"version": 1, "title": title or "Отчёт по результату",
            "subtitle": "Собран по тексту результата · модели не вызывались",
            "summary": summary, "blocks": blocks, "built_from": built_from}
    return spec


def _count_refs(blocks: list) -> int:
    """Сколько пунктов отчёта опираются на текст результата (для summary/тестов)."""
    count = 0

    def visit(items) -> None:
        nonlocal count
        for block in items if isinstance(items, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("source_ref"):
                count += 1
            for key in ("items", "rows", "tabs", "blocks", "nodes", "edges"):
                value = block.get(key)
                if isinstance(value, list):
                    visit(value)

    visit(blocks)
    return count


def validate_spec(spec: dict) -> tuple:
    """(спецификация как есть, ошибки формата, предупреждения).

    Проверяем копию без наших дополнительных полей (``source_ref``/``built_from``):
    reportkit их не знает и предупредил бы «поле отброшено». Отчёт при этом
    хранит ссылки — они нужны клиенту.
    """
    clean = _strip_ext(spec)
    _norm, errors, warnings = base.validate_spec(clean)
    return spec, list(errors), list(warnings)


#: Поля-расширения поверх reportkit: ссылка на строку результата и происхождение
#: отчёта; в строках таблиц — служебные номера частей для схемы связей.
EXT_KEYS = ("source_ref", "built_from")
ROW_KEYS = ("source_ref", "from", "to")


def _strip_ext(value):
    if isinstance(value, dict):
        is_table = value.get("type") == "table"
        out = {}
        for key, item in value.items():
            if key in EXT_KEYS:
                continue
            if is_table and key == "rows" and isinstance(item, list):
                out[key] = [{k: _strip_ext(v) for k, v in row.items() if k not in ROW_KEYS}
                            if isinstance(row, dict) else row
                            for row in item]
                continue
            out[key] = _strip_ext(item)
        return out
    if isinstance(value, list):
        return [_strip_ext(item) for item in value]
    return value


__all__ = ["FORBIDDEN_TABS", "build_from_result", "validate_spec", "KIND_RU"]
