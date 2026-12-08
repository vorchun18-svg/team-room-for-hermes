# -*- coding: utf-8 -*-
"""Интерактивный отчёт из данных задачи (волна 33, пакет R, контракт K5).

Зачем
-----
У задачи может не быть отчёта команды — и это не ошибка. Раньше такой случай
выглядел как «Задача не найдена — возможно, её убрали в архив»: человек видел
ложную причину. Теперь отчёт можно ПОСТРОИТЬ из того, что уже есть в задаче:
картина результата (K2), ТЗ (K1), действующие решения, файлы, этапы и карточки.
Модели не вызываются, работа команды не повторяется.

Правила
-------
* ``build(detail)`` — чистая функция: на вход уже прочитанная деталь задачи
  (``engine_read.request_detail``), на выход — спецификация reportkit
  ``{version, title, subtitle, summary, blocks}``. Ничего не пишет на диск.
* Блоки — только те типы, что уже умеет ``reportkit``/``web/js/report``:
  heading, text, callout, stats, table, checklist, links, tabs.
* ``tabs_from_blocks`` режет отчёт по заголовкам второго уровня: каждая
  смысловая часть — своя вкладка (обзор, картина, ТЗ, решения, ход работы, файлы).
* ``from_markdown`` — Markdown из разрешённой папки → вкладки: ``##`` — вкладка,
  таблицы → блок таблицы, списки → чек-лист, код → блок кода. Без модели.
* Нет данных — не пустота, а честный отчёт: что есть, чего ещё нет и что
  появится. Ошибка разбора данных не роняет страницу.

Данные вымышленные (кофейня, химчистка, грузоперевозки) — фикстуры и тесты.
"""
from __future__ import annotations

import re
import time

#: Пределы — свои, ниже лимитов reportkit: отчёт из данных не должен упираться
#: в валидатор (MAX_BLOCKS=200, строк таблицы 5000).
MAX_TABS = 12
MAX_BLOCKS_PER_TAB = 40
MAX_ROWS = 300
MAX_FILES = 30
MAX_TEXT = 4000
MAX_ITEMS = 24

_WS = re.compile(r"\s+")

#: Подписи состояний по-русски: один смысл — одно слово (как в карте задачи).
STATE_RU = {
    "open": "открыт", "done": "сделан", "closed": "закрыт", "cancelled": "снят",
    "waiting": "ждёт ответа", "answered": "отвечено", "blocking": "держит работу",
    "dismissed": "снят", "proposed": "предложено", "agreed": "согласовано",
    "accepted": "принято", "rejected": "отклонено", "discuss": "обсуждается",
    "disputed": "спорно", "superseded": "заменено", "todo": "не начата",
    "working": "в работе", "review": "на проверке", "failed": "с ошибкой",
    "queued": "в очереди", "ok": "на месте", "partial": "частично",
    "missing": "не сделано", "passed": "сверено", "none": "нет",
}

#: Как назвать части результата — по виду задачи (K2: подписи из картины).
KIND_RU = {
    "code": "блок", "strategy": "направление", "research": "вывод",
    "document": "раздел", "outreach": "этап", "other": "часть",
}

EXPLAIN = (
    "Интерактивный отчёт — это мини-приложение по задаче: вкладки, таблицы, "
    "схемы и связи, которые можно «пощупать». Он нужен сложным задачам, где "
    "результат состоит из многих частей. Для простой задачи он не обязателен: "
    "достаточно свода."
)


def explain() -> str:
    """Что такое интерактивный отчёт — одними и теми же словами для всех задач."""
    return EXPLAIN


# --- мелкие помощники -------------------------------------------------------
def _text(value, limit: int = 240) -> str:
    """Однострочный текст: без переносов, обрезанный с многоточием."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        return ""
    out = _WS.sub(" ", value).strip()
    if len(out) > limit:
        out = out[: max(0, limit - 1)].rstrip() + "…"
    return out


def _as_list(value) -> list:
    return list(value) if isinstance(value, (list, tuple)) else []


def _items(value) -> list:
    """Список словарей (строки тоже принимаем: старые данные бывают простыми)."""
    out = []
    for item in _as_list(value):
        if isinstance(item, dict):
            out.append(item)
        elif isinstance(item, str) and item.strip():
            out.append({"text": item})
    return out


def _state_ru(value) -> str:
    key = _text(value, 30).lower()
    return STATE_RU.get(key) or ("состояние «%s»" % key if key else "состояние неизвестно")


def _files(items, out=None, depth: int = 0) -> list:
    """Плоский список файлов задачи: папки раскрываем на один уровень."""
    out = out if out is not None else []
    if depth > 2:
        return out
    for item in _items(items):
        title = _text(item.get("title"), 160)
        path = _text(item.get("path"), 600)
        if str(item.get("kind") or "") == "folder" and _as_list(item.get("items")):
            _files(item.get("items"), out, depth + 1)
            continue
        if title or path:
            out.append({"title": title or path.rsplit("/", 1)[-1], "path": path,
                        "kind": str(item.get("kind") or "file"),
                        "state": str(item.get("state") or ("ok" if item.get("exists") else "missing"))})
    return out[:MAX_FILES]


# --- картина (K2) и ТЗ (K1): только чтение, без своих правил -----------------
def _picture(detail: dict) -> dict:
    raw = detail.get("picture") if isinstance(detail, dict) else None
    return raw if isinstance(raw, dict) and raw.get("present") else {}


def _spec(detail: dict) -> dict:
    raw = detail.get("spec") if isinstance(detail, dict) else None
    if isinstance(raw, dict) and raw.get("state") not in (None, "", "none"):
        return raw
    return {}


def _labels(picture: dict) -> dict:
    labels = picture.get("labels") if isinstance(picture.get("labels"), dict) else {}
    return {"block": _text(labels.get("block"), 40) or "блок",
            "blocks": _text(labels.get("blocks"), 40) or "блоки"}


# --- вид задачи и объяснение «зачем отчёт» ----------------------------------
def kind_hint(detail: dict) -> tuple:
    """(``simple``|``complex``, почему) — по объёму уже готовых частей задачи.

    Сложная: блоков картины ≥ 4, или пунктов ТЗ ≥ 6, или файлов ≥ 3.
    Всё остальное — простая задача: отчёт не обязателен, но построить можно.
    """
    d = detail if isinstance(detail, dict) else {}
    picture = _picture(d)
    spec = _spec(d)
    blocks = _as_list(picture.get("blocks"))
    items = _as_list(spec.get("items"))
    files = _files(d.get("artifacts"))
    if len(blocks) >= 4 or len(items) >= 6 or len(files) >= 3:
        why = ("В задаче %d %s, %d пунктов ТЗ и %d файлов — по частям удобнее "
               "разбирать во вкладках отчёта." % (len(blocks), _labels(picture)["blocks"],
                                                  len(items), len(files)))
        return "complex", why
    why = ("В задаче пока %d %s, %d пунктов ТЗ и %d файлов — для простой задачи "
           "отчёт не обязателен, хватает свода." % (len(blocks), _labels(picture)["blocks"],
                                                    len(items), len(files)))
    return "simple", why


# --- блоки отчёта -----------------------------------------------------------
def _add(blocks: list, block: dict) -> None:
    if not block:
        return
    if len(blocks) >= MAX_BLOCKS_PER_TAB:
        return
    blocks.append(block)


def _table(blocks: list, title: str, columns: list, rows: list) -> None:
    if not rows:
        return
    _add(blocks, {"type": "table", "title": title, "sortable": True, "filter": True,
                  "columns": columns, "rows": rows[:MAX_ROWS]})


def _picture_blocks(d: dict) -> list:
    """Вкладка «Картина результата» из блока K2; нет картины — None."""
    picture = _picture(d)
    if not picture:
        return []
    labels = _labels(picture)
    blocks: list = []
    headline = _text(picture.get("headline"), 240)
    summary = _text(picture.get("summary_md"), 1500)
    if headline:
        _add(blocks, {"type": "text", "md": "**%s**" % headline})
    if summary:
        _add(blocks, {"type": "text", "md": summary})
    rows = []
    for block in _as_list(picture.get("blocks"))[:MAX_ITEMS]:
        if not isinstance(block, dict):
            continue
        rows.append({"part": _text(block.get("title"), 160) or _text(block.get("id"), 60),
                     "role": _text(block.get("function"), 300) or "—",
                     "state": _state_ru(block.get("status"))})
    _table(blocks, "Из чего состоит результат", [
        {"key": "part", "label": labels["block"].capitalize()},
        {"key": "role", "label": "Что делает"},
        {"key": "state", "label": "Состояние", "type": "status"},
    ], rows)
    key_files = [{"title": _text(item.get("title"), 160) or _text(item.get("path"), 160),
                  "path": _text(item.get("path"), 600),
                  "note": "в файле есть ход обсуждения" if item.get("clean") is False else ""}
                 for item in _items(picture.get("key_files"))[:5]
                 if str(item.get("kind") or "file") == "file" and (_text(item.get("path")))]
    key_files = [item for item in key_files if item.get("title")]
    if key_files:
        _add(blocks, {"type": "links", "items": key_files})
    decisions = [_text(item.get("text"), 200) for item in _items(picture.get("decisions"))[:12]]
    decisions = [text for text in decisions if text]
    if decisions:
        _add(blocks, {"type": "checklist", "items": [{"text": text, "done": True}
                                                     for text in decisions]})
    return blocks


def _spec_blocks(d: dict) -> list:
    """Вкладка «ТЗ» из блока K1; нет ТЗ — None."""
    spec = _spec(d)
    if not spec:
        return []
    blocks: list = []
    goal = _text(spec.get("goal"), 600)
    if goal:
        _add(blocks, {"type": "text", "md": "**Цель.** " + goal})
    results = [_text(item, 300) for item in _as_list(spec.get("results"))[:12]]
    results = [text for text in results if text]
    if results:
        _add(blocks, {"type": "checklist", "items": [{"text": text, "done": False}
                                                     for text in results]})
    rows = []
    for item in _items(spec.get("items"))[:MAX_ITEMS]:
        rows.append({"item": _text(item.get("text"), 300) or _text(item.get("id"), 40),
                     "state": _state_ru(item.get("status")),
                     "where": _text(item.get("where"), 160) or "—"})
    _table(blocks, "Пункты-критерии готовности", [
        {"key": "item", "label": "Пункт ТЗ"},
        {"key": "state", "label": "Состояние", "type": "status"},
        {"key": "where", "label": "Где лежит"},
    ], rows)
    return blocks


def _decisions_blocks(d: dict) -> list:
    rows = []
    for item in _items(d.get("decisions"))[:MAX_ITEMS]:
        if str(item.get("status") or "") in ("rejected", "cancelled", "superseded"):
            continue
        rows.append({"decision": _text(item.get("text"), 240),
                     "state": _state_ru(item.get("status") or "proposed")})
    if not rows:
        return []
    blocks: list = []
    _table(blocks, "Действующие решения", [
        {"key": "decision", "label": "Решение"},
        {"key": "state", "label": "Состояние", "type": "status"},
    ], rows)
    return blocks


def _work_blocks(d: dict) -> list:
    blocks: list = []
    steps = []
    for item in _items(d.get("next_steps"))[:MAX_ITEMS]:
        steps.append({"step": _text(item.get("text"), 240),
                      "state": _state_ru(item.get("state") or "open"),
                      "owner": _text(item.get("owner"), 60) or "—"})
    steps = [row for row in steps if row["step"]]
    _table(blocks, "Этапы", [
        {"key": "step", "label": "Этап"},
        {"key": "state", "label": "Состояние", "type": "status"},
        {"key": "owner", "label": "Кто ведёт"},
    ], steps)
    cards = []
    for node in _items(d.get("tree"))[:MAX_ITEMS]:
        if str(node.get("id") or "") == str(d.get("id") or ""):
            continue
        cards.append({"card": _text(node.get("title"), 160) or _text(node.get("id"), 40),
                      "role": _text(node.get("role"), 40) or "исполнитель",
                      "state": _state_ru(node.get("status"))})
    _table(blocks, "Кто чем занят", [
        {"key": "card", "label": "Карточка"},
        {"key": "role", "label": "Роль"},
        {"key": "state", "label": "Состояние", "type": "status"},
    ], cards)
    questions = []
    for item in _items(d.get("open_questions"))[:MAX_ITEMS]:
        questions.append({"question": _text(item.get("text"), 240),
                          "state": _state_ru("answered" if item.get("answered") else
                                             (item.get("state") or "waiting")),
                          "answer": _text(item.get("answer"), 160) or "—"})
    questions = [row for row in questions if row["question"]]
    _table(blocks, "Вопросы", [
        {"key": "question", "label": "Вопрос"},
        {"key": "state", "label": "Состояние", "type": "status"},
        {"key": "answer", "label": "Ответ"},
    ], questions)
    return blocks


def _files_blocks(d: dict) -> list:
    files = _files(d.get("artifacts"))
    links = [{"title": item["title"], "path": item["path"]}
             for item in files if item.get("path")]
    if not links:
        return []
    return [{"type": "links", "items": links}]


# --- сборка отчёта ----------------------------------------------------------
def build(detail: dict) -> dict:
    """Спецификация отчёта (reportkit) из данных задачи. Модели не вызываются."""
    d = detail if isinstance(detail, dict) else {}
    title = _text(d.get("title_short"), 120) or _text(d.get("title"), 120) or "Задача"
    blocks: list = [
        {"type": "callout", "tone": "info", "title": "Отчёт собран из данных задачи",
         "md": ("Модели не вызывались: это снимок того, что уже есть в задаче — "
                "картина результата, ТЗ, действующие решения, ход работы и файлы. "
                "Обновляется кнопкой «Построить заново».")},
    ]
    picture = _picture(d)
    labels = _labels(picture)
    files = _files(d.get("artifacts"))
    _add(blocks, {"type": "stats", "items": [
        {"label": labels["blocks"].capitalize(), "value": len(_as_list(picture.get("blocks"))),
         "tone": "info"},
        {"label": "Пунктов ТЗ", "value": len(_as_list(_spec(d).get("items"))), "tone": "info"},
        {"label": "Решений", "value": len(_items(d.get("decisions"))), "tone": "info"},
        {"label": "Файлов", "value": len(files), "tone": "info"},
    ]})

    parts = (
        ("Картина результата", _picture_blocks(d)),
        ("ТЗ", _spec_blocks(d)),
        ("Решения", _decisions_blocks(d)),
        ("Ход работы", _work_blocks(d)),
        ("Файлы", _files_blocks(d)),
    )
    for heading, part in parts:
        if not part:
            continue
        _add(blocks, {"type": "heading", "text": heading, "level": 2})
        for block in part:
            _add(blocks, block)

    if len(blocks) <= 3:
        _add(blocks, {"type": "callout", "tone": "warn", "title": "Пока почти нечего показывать",
                      "md": ("В задаче ещё нет картины, ТЗ, решений, этапов и файлов. "
                             "Отчёт наполнится, когда команда начнёт работу: постройте "
                             "его позже.")})

    summary = ("Снимок задачи «%s»: %s — %d, пунктов ТЗ — %d, решений — %d, файлов — %d."
               % (title, labels["blocks"], len(_as_list(picture.get("blocks"))),
                  len(_as_list(_spec(d).get("items"))), len(_items(d.get("decisions"))),
                  len(files)))
    return {"version": 1, "title": "Отчёт по задаче: " + title,
            "subtitle": "Собран приложением из данных задачи · модели не вызывались",
            "summary": summary, "blocks": blocks}


def tabs_from_blocks(blocks: list, fallback: str = "Обзор") -> list:
    """Вкладки по заголовкам второго уровня: ``[{id, title, blocks}]``.

    W35-B: если у заголовка есть ``source_ref`` (ссылка на место в тексте
    результата), вкладка получает её же — «каждая вкладка ссылается на источник».
    Старые блоки поля не несут, поэтому прежнее поведение не меняется.
    """
    tabs: list = []
    current = {"id": "t1", "title": _text(fallback, 80) or "Обзор", "blocks": []}
    for block in _as_list(blocks):
        if not isinstance(block, dict):
            continue
        if block.get("type") == "heading" and int(block.get("level") or 2) == 2:
            title = _text(block.get("text"), 80)
            if current["blocks"]:
                tabs.append(current)
                current = {"id": "t%d" % (len(tabs) + 1), "title": title or "Часть",
                           "blocks": []}
            else:
                current["title"] = title or current["title"]
            if isinstance(block.get("source_ref"), dict):
                current["source_ref"] = dict(block["source_ref"])
            continue
        if len(current["blocks"]) < MAX_BLOCKS_PER_TAB:
            current["blocks"].append(block)
    if current["blocks"] or not tabs:
        tabs.append(current)
    if len(tabs) > MAX_TABS:
        tabs = tabs[:MAX_TABS]
    for tab in tabs:
        # W35-B: у каждой вкладки есть ссылка на текст результата — берём у
        # заголовка, а если его нет (первая вкладка «Обзор») — у первого блока.
        if not isinstance(tab.get("source_ref"), dict):
            for block in tab.get("blocks") or []:
                if isinstance(block, dict) and isinstance(block.get("source_ref"), dict):
                    tab["source_ref"] = dict(block["source_ref"])
                    break
    return tabs


def report_object(spec: dict, rid: str, source: str = "built") -> dict:
    """Отчёт в форме K5: ``{id, title, tabs, spec, source}``.

    ``tabs`` — контракт (по ним строится оглавление и проверяются тесты),
    ``spec`` — то же для общего рендерера отчётов (reportkit), без второй сборки.
    W35-B: ``built_from`` (по какому результату построен) поднимается в объект
    отчёта, если он есть в спецификации.
    """
    spec = spec if isinstance(spec, dict) else {}
    tabs = tabs_from_blocks(spec.get("blocks"))
    out = {"id": _text(rid, 60), "title": _text(spec.get("title"), 200) or "Отчёт",
           "subtitle": _text(spec.get("subtitle"), 200),
           "summary": _text(spec.get("summary"), 1500),
           "tabs": tabs, "spec": spec, "source": source,
           "version": int(spec.get("version") or 1)}
    if isinstance(spec.get("built_from"), dict):
        out["built_from"] = dict(spec["built_from"])
    return out


# --- Markdown → вкладки -----------------------------------------------------
_FENCE = re.compile(r"^\s*(```+|~~~+)\s*([A-Za-z0-9_+-]*)\s*$")
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_BULLET = re.compile(r"^\s*[-*+]\s+(.*)$")
_NUMBERED = re.compile(r"^\s*\d+[.)]\s+(.*)$")
_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_NUM = re.compile(r"^-?\d{1,3}(?:[ \u00a0]\d{3})*(?:[.,]\d+)?$|^-?\d+(?:[.,]\d+)?$")


def _cell(value: str) -> str:
    return _WS.sub(" ", str(value or "")).strip()


def _split_row(line: str) -> list:
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|"):
        text = text[:-1]
    return [_cell(cell) for cell in text.split("|")]


def _column_type(values: list) -> str:
    sample = [value for value in values if value not in ("", "—")]
    if not sample:
        return "text"
    if all(value.endswith("%") for value in sample):
        return "percent"
    if all(_NUM.match(value.replace("%", "")) for value in sample):
        return "number"
    if all(_DATE.match(value) for value in sample):
        return "date"
    return "text"


def _cell_value(value: str, ctype: str):
    if not value:
        return None
    if ctype == "number":
        try:
            return float(value.replace(" ", "").replace("\u00a0", "").replace(",", "."))
        except ValueError:
            return value
    if ctype == "percent":
        try:
            return float(value.replace("%", "").replace(",", ".").strip())
        except ValueError:
            return value
    return value


def _table_from_lines(lines: list, index: int, out: list) -> int:
    """Таблица из строк ``| … |``; возвращает индекс после таблицы."""
    header = _split_row(lines[index])
    rows_raw = []
    cursor = index + 2
    while cursor < len(lines) and lines[cursor].strip().startswith("|"):
        rows_raw.append(_split_row(lines[cursor]))
        cursor += 1
    width = len(header)
    columns, types, keys = [], [], []
    for i, label in enumerate(header):
        key = "c%d" % (i + 1)
        values = [row[i] if i < len(row) else "" for row in rows_raw]
        ctype = _column_type(values)
        types.append(ctype)
        keys.append(key)
        col = {"key": key, "label": label or ("Колонка %d" % (i + 1))}
        if ctype in ("number", "percent", "date", "status"):
            col["type"] = "status" if ctype == "status" else ctype
        columns.append(col)
    rows = []
    for raw in rows_raw:
        row = {}
        for i, key in enumerate(keys):
            value = raw[i] if i < len(raw) else ""
            converted = _cell_value(value, types[i])
            row[key] = "—" if converted is None else converted
        for i in range(len(raw), width):
            row[keys[i]] = "—"
        rows.append(row)
    if width and rows:
        out.append({"type": "table", "columns": columns, "rows": rows[:MAX_ROWS]})
    return cursor


def _list_from_lines(lines: list, index: int, out: list, ordered: bool) -> int:
    items, cursor = [], index
    pattern = _NUMBERED if ordered else _BULLET
    while cursor < len(lines):
        match = pattern.match(lines[cursor])
        if not match:
            break
        body = _cell(match.group(1))
        done = False
        if body.startswith("[x]") or body.startswith("[X]"):
            done, body = True, body[3:].strip()
        elif body.startswith("[ ]"):
            done, body = False, body[3:].strip()
        if body:
            items.append({"text": body[:400], "done": done})
        cursor += 1
    if items:
        out.append({"type": "checklist", "items": items[:MAX_ITEMS]})
    return cursor


def from_markdown(text: str, title: str = "") -> dict:
    """Markdown → спецификация отчёта: ``##`` — вкладки, таблицы, списки, код.

    Разбор построчный, без модели. Битые фрагменты (незакрытый код, кривая
    таблица) не роняют отчёт: текст остаётся текстом.
    """
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    doc_title = _text(title, 200)
    blocks: list = []
    paragraph: list = []
    index = 0

    def flush() -> None:
        if not paragraph:
            return
        body = " ".join(line.strip() for line in paragraph if line.strip()).strip()
        paragraph.clear()
        if not body:
            return
        if body.startswith("> "):
            blocks.append({"type": "callout", "tone": "info", "md": body[2:][:MAX_TEXT]})
        elif body:
            blocks.append({"type": "text", "md": body[:MAX_TEXT]})

    while index < len(lines) and len(blocks) < MAX_TABS * MAX_BLOCKS_PER_TAB:
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            flush()
            index += 1
            continue
        fence = _FENCE.match(line)
        if fence:
            flush()
            fence_text, cursor = [], index + 1
            while cursor < len(lines) and not _FENCE.match(lines[cursor]):
                fence_text.append(lines[cursor])
                cursor += 1
            blocks.append({"type": "code", "lang": _text(fence.group(2), 20) or "text",
                           "text": "\n".join(fence_text)[:MAX_TEXT]})
            index = cursor + 1
            continue
        heading = _HEADING.match(line)
        if heading:
            flush()
            level = len(heading.group(1))
            head = _cell(heading.group(2))
            if level == 1:
                if not doc_title:
                    doc_title = head
                blocks.append({"type": "heading", "text": head, "level": 2})
            else:
                blocks.append({"type": "heading", "text": head,
                               "level": min(3, level) if level > 2 else 2})
            index += 1
            continue
        if stripped.startswith("|") and index + 1 < len(lines) and _SEPARATOR.match(lines[index + 1]):
            flush()
            index = _table_from_lines(lines, index, blocks)
            continue
        if _BULLET.match(line):
            flush()
            index = _list_from_lines(lines, index, blocks, ordered=False)
            continue
        if _NUMBERED.match(line):
            flush()
            index = _list_from_lines(lines, index, blocks, ordered=True)
            continue
        if stripped in ("---", "***", "___"):
            flush()
            index += 1
            continue
        paragraph.append(line)
        index += 1
    flush()

    if not doc_title:
        for block in blocks:
            if block.get("type") == "heading":
                doc_title = _text(block.get("text"), 200)
                break
    doc_title = doc_title or "Отчёт из файла"
    if not blocks:
        blocks = [{"type": "callout", "tone": "warn", "title": "В файле нет текста",
                   "md": "Файл прочитан, но в нём не нашлось ни заголовков, ни таблиц, ни списков."}]
    return {"version": 1, "title": doc_title,
            "subtitle": "Собран из Markdown-файла · модели не вызывались",
            "blocks": blocks}


# --- проверка формата -------------------------------------------------------
def validate_spec(spec: dict) -> tuple:
    """(нормализованная спецификация, ошибки, предупреждения).

    Использует общий валидатор reportkit; если его нет рядом — отдаёт как есть.
    Ошибки не бросаем: клиент покажет отчёт с замечаниями, а не пустоту.
    """
    try:
        from reportkit.validate import validate          # общий валидатор продукта
    except ImportError:
        try:
            from .reports import _validate as validate   # запасной путь пакета
        except Exception:                                # noqa: BLE001
            return spec, [], []
    try:
        return validate(spec)
    except Exception as exc:                             # noqa: BLE001
        return spec, ["проверка отчёта не удалась: %s" % exc], []


def now() -> int:
    return int(time.time())
