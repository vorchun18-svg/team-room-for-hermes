# -*- coding: utf-8 -*-
"""K2 волны 36: «что изменилось в ТЗ» между сохранёнными версиями.

Считается по файлам ``data/state/specs/<rid>/v<N-1>.md`` и ``v<N>.md`` —
никаких моделей и никаких догадок. Пункт — элемент списка или абзац под
заголовком ``##``; пункты сопоставляются построчно через :mod:`difflib`
(:class:`difflib.SequenceMatcher`). Различия отдаются формой::

    changes: {from_version, to_version, unchanged_count,
              items: [{id, kind: "changed"|"added"|"removed",
                       title, before, after, reason, anchor}]}

``reason`` берётся ТОЛЬКО из необязательного блока руководителя ``changes``
(JSON-комментарий или metadata карточки): ``{"items":[{"id":"i2",
"reason":"…"}]}``, ``[{"id":…,"reason":…}]`` или ``{"i2":"…"}``. Нет блока —
пустая строка (не выдумываем).

Версия 1 (и отсутствие файлов) → ``changes: null``.

Публично::

    SECTION_CRITERIA, parse_items(md), diff_versions(old_md, new_md)
    changes_for(cfg, rid, version, reasons=None)
    leader_reasons(cfg, room, rid, thread=None, meta=None)
"""
from __future__ import annotations

import difflib
import re

try:                                    # пакетный и «плоский» импорт
    from . import task_spec as spec_mod
except ImportError:                     # pragma: no cover
    import task_spec as spec_mod        # type: ignore

#: Секция пунктов-критериев: её элементы совпадают с `spec.items[]` (id i1..iN).
SECTION_CRITERIA = "Пункты-критерии готовности"
MAX_TEXT = 800
MAX_TITLE = 120

_VERSION_LINE = re.compile(r"^Версия\s*:\s*\d+\.?\s*$", re.IGNORECASE)
_BULLET = re.compile(r"^[-*+]\s+")
_CHECKBOX = re.compile(r"^\[[ xX]\]\s+")


def _short(text, limit: int = MAX_TITLE) -> str:
    """Обрезка по границе предложения/слова с «…» — слово не рвётся (P2-5)."""
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    cut = value[: max(1, limit - 1)]
    edge = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if edge >= max(20, (limit - 1) // 3):
        return cut[: edge + 1].rstrip() + "…"
    space = cut.rfind(" ")
    if space >= 20:
        cut = cut[:space]
    else:
        hyphen = max(cut.rfind("-"), cut.rfind("/"))
        if hyphen >= 20:
            cut = cut[:hyphen]
    return cut.rstrip(" ,;:—–-") + "…"


def _norm(text) -> str:
    return " ".join(str(text or "").lower().replace("ё", "е").split())


def _slug(section: str, index: int) -> str:
    """Стабильный id пункта не из критериев: `goal`, `result-2`, `section-3`."""
    low = _norm(section)
    if not section:
        return "root-%d" % index
    if low.startswith("цель"):
        return "goal"
    mapping = {"результаты": "result", "что будет результатом": "outcome"}
    for key, prefix in mapping.items():
        if low.startswith(key):
            return "%s-%d" % (prefix, index)
    letters = re.sub(r"[^0-9a-zа-я]+", "-", low).strip("-")
    return "%s-%d" % (letters[:24] or "item", index)


def parse_items(md) -> list:
    """Разобрать Markdown ТЗ на пункты: элемент списка или абзац под заголовком.

    Заголовки ``#``/``##`` задают секцию и в пункты не входят; строка версии
    («Версия: N.») пропускается — иначе каждая версия меняла бы пустой пункт.
    """
    items: list = []
    section = ""
    lines = str(md or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    index = 0
    while index < len(lines):
        line = lines[index].rstrip()
        stripped = line.strip()
        index += 1
        if not stripped:
            continue
        if stripped.startswith("## "):
            section = stripped[3:].strip()
            continue
        if stripped.startswith("# "):
            continue
        if _VERSION_LINE.match(stripped):
            continue
        if _BULLET.match(stripped):
            text = _BULLET.sub("", stripped)
            text = _CHECKBOX.sub("", text).strip()
            if text:
                items.append({"section": section, "kind": "list", "text": text})
            continue
        # Абзац: собираем строки до пустой/заголовка/элемента списка.
        buf = [stripped]
        while index < len(lines):
            nxt = lines[index].rstrip()
            nxt_stripped = nxt.strip()
            if not nxt_stripped or nxt_stripped.startswith("#") or _BULLET.match(nxt_stripped):
                break
            buf.append(nxt_stripped)
            index += 1
        text = " ".join(buf).strip()
        if text and not _VERSION_LINE.match(text):
            items.append({"section": section, "kind": "paragraph", "text": text})
    return items


def _item_id(item: dict, new_position: int, old_position: int, used: set,
             removed: bool = False) -> str:
    """id пункта: i<N> для критериев, иначе секция; повторы получают суффикс."""
    section = str(item.get("section") or "")
    text = str(item.get("text") or "")
    if section == SECTION_CRITERIA:
        base = "i%d" % ((old_position if removed else new_position) + 1)
        if removed:
            base = "old-" + base
    else:
        base = _slug(section, (old_position if removed else new_position) + 1)
    ident, number = base, 1
    while ident in used:
        number += 1
        ident = "%s-%d" % (base, number)
    used.add(ident)
    return ident


def _reason_lookup(reasons, ident: str, title: str) -> str:
    """Причина изменения: по id пункта или по его заголовку (без догадок)."""
    if not isinstance(reasons, dict) or not reasons:
        return ""
    for key in (str(ident or "").lower(), _norm(title)):
        value = reasons.get(key)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())[:500]
    return ""


def _entry(kind: str, item: dict, ident: str, before: str, after: str,
           reasons, anchor_id: str) -> dict:
    title = _short(after or before)
    return {"id": ident, "kind": kind, "title": title,
            "section": str(item.get("section") or ""),
            "before": _short(before, MAX_TEXT), "after": _short(after, MAX_TEXT),
            "reason": _reason_lookup(reasons, anchor_id or ident, title),
            "anchor": {"kind": "spec", "ref": anchor_id or ident, "label": title}}


def diff_versions(old_md, new_md, reasons=None) -> dict:
    """Посчитать различия пунктов двух версий ТЗ (без версий — их добавляет вызывающий)."""
    old_items = parse_items(old_md)
    new_items = parse_items(new_md)
    sections: list = []
    for item in old_items + new_items:
        section = str(item.get("section") or "")
        if section not in sections:
            sections.append(section)
    out: list = []
    unchanged = 0
    used: set = set()
    for section in sections:
        old_rows = [item for item in old_items if str(item.get("section") or "") == section]
        new_rows = [item for item in new_items if str(item.get("section") or "") == section]
        matcher = difflib.SequenceMatcher(
            None, [_norm(item["text"]) for item in old_rows],
            [_norm(item["text"]) for item in new_rows], autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                unchanged += i2 - i1
                continue
            if tag == "delete":
                for offset, row in enumerate(old_rows[i1:i2]):
                    ident = _item_id(row, j1 + offset, i1 + offset, used, removed=True)
                    out.append(_entry("removed", row, ident, row["text"], "", reasons, ident))
                continue
            if tag == "insert":
                for offset, row in enumerate(new_rows[j1:j2]):
                    ident = _item_id(row, j1 + offset, i1 + offset, used)
                    out.append(_entry("added", row, ident, "", row["text"], reasons, ident))
                continue
            # replace: пара «было → стало», лишние — удалены/добавлены.
            pairs = min(i2 - i1, j2 - j1)
            for step in range(pairs):
                old_row, new_row = old_rows[i1 + step], new_rows[j1 + step]
                ident = _item_id(new_row, j1 + step, i1 + step, used)
                out.append(_entry("changed", new_row, ident, old_row["text"],
                                  new_row["text"], reasons, ident))
            for step in range(pairs, i2 - i1):
                row = old_rows[i1 + step]
                ident = _item_id(row, j1 + step, i1 + step, used, removed=True)
                out.append(_entry("removed", row, ident, row["text"], "", reasons, ident))
            for step in range(pairs, j2 - j1):
                row = new_rows[j1 + step]
                ident = _item_id(row, j1 + step, i1 + step, used)
                out.append(_entry("added", row, ident, "", row["text"], reasons, ident))
    # Перестановка пунктов не должна выглядеть как «удалён + добавлен» (P2-3):
    # одинаковый текст в removed и added — это неизменённый пункт.
    buckets: dict = {}
    for entry in out:
        if entry["kind"] == "removed":
            buckets.setdefault((entry["section"], _norm(entry["before"])), []).append(entry)
    taken: set = set()
    drop: set = set()
    for entry in out:
        if entry["kind"] != "added":
            continue
        bucket = buckets.get((entry["section"], _norm(entry["after"])))
        if bucket:
            drop.add(id(entry))
            taken.add(id(bucket.pop()))
            unchanged += 1
    if drop:
        out = [entry for entry in out
               if id(entry) not in drop and id(entry) not in taken]
    return {"from_version": 0, "to_version": 0, "unchanged_count": unchanged, "items": out}


def changes_for(cfg, rid: str, version: int, reasons=None):
    """``spec.changes`` для детали задачи: v(N-1).md → vN.md или ``None``."""
    try:
        version = int(version or 0)
    except (TypeError, ValueError):
        return None
    if version < 2:
        return None                       # версия 1 — сравнивать не с чем
    try:
        old_path = spec_mod.version_path(cfg, rid, version - 1)
        new_path = spec_mod.version_path(cfg, rid, version)
        if not old_path.is_file() or not new_path.is_file():
            return None
        old_md = old_path.read_text(encoding="utf-8", errors="replace")
        new_md = new_path.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return None
    if not old_md.strip() or not new_md.strip():
        return None
    data = diff_versions(old_md, new_md, reasons)
    data["from_version"] = version - 1
    data["to_version"] = version
    return data


def _norm_reasons(block) -> dict:
    """Блок руководителя `changes` → {id/заголовок: причина}."""
    out: dict = {}
    if isinstance(block, list):
        rows = block
    elif isinstance(block, dict):
        rows = block.get("items")
        if not isinstance(rows, list):
            rows = [block] if any(key in block for key in ("id", "title")) else []
            if not rows:
                for key, value in block.items():
                    if isinstance(value, str) and value.strip():
                        out[str(key).lower()] = value.strip()
                    elif isinstance(value, dict) and isinstance(value.get("reason"), str):
                        out[str(value.get("id") or key).lower()] = value["reason"].strip()
                return out
    else:
        return out
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        reason = row.get("reason") or row.get("why")
        if not isinstance(reason, str) or not reason.strip():
            continue
        reason = " ".join(reason.split())[:500]
        ident = str(row.get("id") or row.get("ref") or "").strip()
        title = str(row.get("title") or row.get("text") or "").strip()
        if ident:
            out[ident.lower()] = reason
        if title:
            out[_norm(title)] = reason
    return out


def leader_reasons(cfg, room, rid: str, thread=None, meta=None) -> dict:
    """Причины изменений из необязательного блока руководителя ``changes``."""
    try:
        found = spec_mod._latest_block(cfg, room, rid, "changes", thread, meta)  # noqa: SLF001
        return _norm_reasons(found.get("block"))
    except Exception:                     # noqa: BLE001 - причины вторичны
        return {}


__all__ = ["SECTION_CRITERIA", "parse_items", "diff_versions", "changes_for",
           "leader_reasons"]
