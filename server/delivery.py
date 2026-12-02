# -*- coding: utf-8 -*-
"""W34-C1 (Д77 б, Д79, Д80): что система сделала с вводом человека.

Контракт K3 волны 34: у каждого сообщения человека в ленте есть ``delivery``,
в детали задачи — ``activity`` и ``viewer``; имя владельца — настройка.

Источник правды — доказательства, а не обещания: комментарии ленты, карточки
дерева задачи (созданные по сообщению), версии свода/ТЗ и журнал приложения
(``<state>/delivery.jsonl``), который пишется в момент передачи сообщения.
Нет доказательства — состояние ``sent`` (записано, руководителю ещё не ушло),
а не выдуманное «учтено».

Внутренний id автора ``mikhail`` НЕ меняется (сотни записей в данных): меняется
только подпись — ``viewer.name`` (по умолчанию «Вы»).
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

#: Внутренний id человека в данных. Не переименовывается (совместимость).
OWNER_ID = "mikhail"
#: Подпись по умолчанию, пока имя не задано в настройках.
DEFAULT_NAME = "Вы"
NAME_MAX = 60

#: Карточка считается незавершённой, пока её статус здесь.
OPEN_STATUSES = ("running", "queued", "ready", "triage", "review", "reviewing",
                 "waiting", "waiting_quota", "blocked", "paused")
#: Карточка завершилась плохо.
FAILED_STATUSES = ("failed", "error", "cancelled", "canceled")

#: Перечисление состояний доставки K3 (одна словарная пара для сервера и клиента).
DELIVERY_STATES = ("sent", "received", "working", "accounted", "not_accounted", "failed")

#: Волна 33 уже писала в это же поле свои состояния (свод: applied / declined / waiting).
#: K3 волны 34 — одна словарная пара, поэтому старое состояние ПЕРЕВОДИМ, а поля
#: `text`/`version`/`cards` оставляем: клиент волны 33 и новый клиент видят одно и то же.
LEGACY_STATE_MAP = {"applied": "accounted", "applied_nochange": "accounted",
                    "declined": "not_accounted", "waiting": "sent", "working": "working"}


def _merge_legacy(base: dict, out: dict) -> dict:
    """Слить доставку волны 33 (свод) с K3: K3-поля главнее, старое — сохраняем."""
    if not isinstance(base, dict) or not base:
        return out
    merged = dict(base)
    merged.update(out)
    state = LEGACY_STATE_MAP.get(str(base.get("state") or ""), out["state"])
    if str(base.get("state") or "") in ("waiting", "working") and out["state"] != "sent":
        state = out["state"]           # слабое свидетельство свода не перебивает K3
    if state == "accounted":
        version = base.get("version")
        if version:
            merged["version_accounted"] = int(version)
            merged["reason"] = "Учтено в версии %d" % int(version)
        elif not out.get("version_accounted"):
            merged["reason"] = str(base.get("text") or "Учтено в своде")
        state = "accounted"
    elif state == "not_accounted" and not merged.get("reason"):
        merged["reason"] = str(base.get("text") or base.get("reason") or "Не учтено")
    elif state == "sent" and base.get("text"):
        merged["reason"] = str(base.get("text"))
    merged["state"] = state
    return merged

#: Окно, в котором второй комментарий с тем же текстом считается копией
#: для руководителя (карточка «Уточнение»), а не новым сообщением человека.
COPY_WINDOW_S = 900


def _state_dir(cfg) -> Path:
    value = getattr(cfg, "state_dir", None)
    if value is None and isinstance(cfg, dict):
        value = cfg.get("state_dir")
    return Path(value) if value else Path(".")


def owner_path(cfg) -> Path:
    return _state_dir(cfg) / "owner.json"


def _clean_name(value) -> str:
    name = " ".join(str(value or "").split())
    return name[:NAME_MAX]


_OWNER_CACHE: dict = {}


def owner(cfg) -> dict:
    """``{id: "mikhail", name}`` — подпись владельца из настроек (по умолчанию «Вы»).

    Файл читается один раз на изменение (кэш по mtime/размеру): лента зовёт это
    на каждое сообщение человека, и лишние чтения с диска ни к чему.
    """
    name = ""
    path = owner_path(cfg)
    try:
        stat = path.stat() if path.is_file() else None
        if stat is not None:
            key = (int(stat.st_mtime_ns), int(stat.st_size))
            cached = _OWNER_CACHE.get(str(path))
            if cached and cached[0] == key:
                return {"id": OWNER_ID, "name": cached[1]}
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                name = _clean_name(data.get("name"))
            _OWNER_CACHE[str(path)] = (key, name or DEFAULT_NAME)
    except (OSError, ValueError):        # битый файл настроек — прежняя подпись, не падение
        name = ""
    return {"id": OWNER_ID, "name": name or DEFAULT_NAME}


def set_owner(cfg, name) -> dict:
    """Сохранить имя владельца. Пустое имя — отказ (подпись не исчезает молча)."""
    clean = _clean_name(name)
    if not clean:
        raise ValueError("Имя не может быть пустым")
    path = owner_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"name": clean, "updated_at": int(time.time())},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    _OWNER_CACHE.pop(str(path), None)
    return {"ok": True, "viewer": {"id": OWNER_ID, "name": clean},
            "message": "Имя владельца сохранено: %s." % clean, "at": int(time.time())}


# ------------------------------------------------------------------ журнал ---
def journal_path(cfg) -> Path:
    return _state_dir(cfg) / "delivery.jsonl"


def record(cfg, rid: str, item_id: str, **fields) -> None:
    """Записать факт передачи (не роняет отправку: журнал вторичен)."""
    try:
        path = journal_path(cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        row = {"rid": str(rid), "item_id": str(item_id), "at": int(time.time())}
        row.update({key: value for key, value in fields.items() if value is not None})
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def journal_map(cfg, rid: str) -> dict:
    """Последняя запись журнала на сообщение: ``{item_id: {...}}``."""
    out: dict = {}
    path = journal_path(cfg)
    try:
        if not path.is_file():
            return out
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or str(row.get("rid")) != str(rid):
                continue
            item_id = str(row.get("item_id") or "")
            if item_id:
                out[item_id] = row
    except OSError:
        return out
    return out


# ------------------------------------------------------------------ версии ---
_VERSION_RE = re.compile(r"^Версия\s+(\d+)\s+готова", re.UNICODE)


def versions_of(thread) -> list:
    """``[(version, at)]`` из событий ленты «Версия N готова»."""
    out = []
    for item in thread or []:
        if not isinstance(item, dict):
            continue
        match = _VERSION_RE.match(str(item.get("text") or "").strip())
        if match:
            out.append((int(match.group(1)), int(item.get("at") or 0)))
    return sorted(out)


def _cards(detail) -> list:
    nodes = []
    for node in (detail or {}).get("tree") or []:
        if isinstance(node, dict) and node.get("id"):
            nodes.append(node)
    return nodes


def _copy_card(item, human_items, root: str) -> str:
    """Карточка, в которую легла копия сообщения (тот же текст, другое время ≤ окна)."""
    text = str(item.get("text") or "")
    if not text:
        return ""
    at = int(item.get("at") or 0)
    for other in human_items:
        if other is item:
            continue
        if str(other.get("text") or "") != text:
            continue
        task_id = str(other.get("task_id") or "")
        if not task_id or task_id == root:
            continue
        if abs(int(other.get("at") or 0) - at) <= COPY_WINDOW_S:
            return task_id
    return ""


def delivery_for(cfg, rid: str, item: dict, *, human_items, cards, versions,
                 journal: dict, now: int | None = None) -> dict:
    """Состояние доставки одного сообщения человека — по доказательствам."""
    now = int(now or time.time())
    item_id = str(item.get("id") or "")
    text = str(item.get("text") or "")
    chars = len(text)
    at = int(item.get("at") or 0) or now
    saved = journal.get(item_id) or {}
    card_id = str(saved.get("card_id") or "") or _copy_card(item, human_items, rid)
    chars_delivered = saved.get("chars_delivered")
    truncated = bool(saved.get("truncated"))
    if chars_delivered is None:
        chars_delivered = chars
    chars_delivered = max(0, min(int(chars_delivered), chars))
    out = {"state": "sent", "chars": chars, "chars_delivered": chars_delivered,
           "truncated": bool(truncated or chars_delivered < chars), "card_id": card_id or None,
           "version_accounted": 0, "reason": "", "at": at}

    card = next((node for node in cards if str(node.get("id")) == card_id), None) if card_id else None
    status = str((card or {}).get("status") or "").lower()
    finished_at = int((card or {}).get("finished_at") or 0)
    # C-14 (волна 34): «не учтено» — вывод по ВСЕЙ задаче, а не по одной карточке.
    # Пока в дереве есть незавершённая работа, итог ещё не выпущен: сообщение
    # «в работе», даже если его собственная карточка уже завершилась.
    task_working = any(str(node.get("status") or "").lower() in OPEN_STATUSES for node in cards)

    if str(saved.get("state") or "") == "failed" or status in FAILED_STATUSES:
        out["state"] = "failed"
        out["reason"] = "Руководитель не смог обработать сообщение — попробуйте отправить ещё раз"
        return out
    if card is not None and status in OPEN_STATUSES:
        out["state"] = "working"
        out["reason"] = "Руководитель работает над сообщением"
        return out
    version = next(((number, when) for number, when in reversed(versions) if when >= at), None)
    if version is not None:
        out["state"] = "accounted"
        out["version_accounted"] = int(version[0])
        out["reason"] = "Учтено в версии %d" % int(version[0])
        return out
    if card is not None and (finished_at or status in ("done", "completed")):
        if task_working:
            out["state"] = "working"
            out["reason"] = "Руководитель работает над задачей — итог ещё не выпущен"
            return out
        out["state"] = "not_accounted"
        out["reason"] = ("Карточка руководителя завершена, но новой версии свода или ТЗ нет — "
                         "сообщение не учтено")
        return out
    reaction = 0
    for other in (item.get("_reactions") or []):
        if int(other or 0) > at:
            reaction = int(other)
            break
    if reaction or card is not None:
        out["state"] = "received"
        out["reason"] = "Передано руководителю, ответа пока нет"
        return out
    out["reason"] = "Записано в ленту — руководителю ещё не передано"
    return out


def attach(cfg, room, rid: str, detail: dict, thread=None) -> dict:
    """Разложить ``delivery`` по ленте + ``activity`` и ``viewer`` в деталь (K3)."""
    if not isinstance(detail, dict):
        return detail
    rid = str(rid)
    items = thread if isinstance(thread, list) else detail.get("thread")
    items = items if isinstance(items, list) else []
    viewer = owner(cfg)
    detail["viewer"] = dict(viewer)
    human = [item for item in items
             if isinstance(item, dict) and str(item.get("author_kind") or "") == "mikhail"]
    cards = _cards(detail)
    versions = versions_of(items)
    journal = journal_map(cfg, rid)
    reactions = sorted(int(item.get("at") or 0) for item in items
                       if isinstance(item, dict) and str(item.get("author_kind")) == "agent")
    for item in human:
        item["author_label"] = viewer["name"]           # Д79: подпись — из настройки
        item["_reactions"] = reactions
        base = item.get("delivery") if isinstance(item.get("delivery"), dict) else {}
        item["delivery"] = _merge_legacy(base, delivery_for(
            cfg, rid, item, human_items=human, cards=cards, versions=versions, journal=journal))
        item.pop("_reactions", None)
    detail["activity"] = activity_of(detail, items)
    return detail


def activity_of(detail, thread=None) -> dict:
    """``activity``: идёт работа, пока есть незавершённые карточки задачи (K3)."""
    detail = detail if isinstance(detail, dict) else {}
    cards = _cards(detail)
    open_cards = [node for node in cards if str(node.get("status") or "").lower() in OPEN_STATUSES]
    done = len(cards) - len(open_cards)
    starts = [int(node.get("started_at") or 0) for node in open_cards if node.get("started_at")]
    started = min(starts) if starts else 0
    short = [{"id": str(node.get("id") or ""), "title": str(node.get("title") or ""),
              "status": str(node.get("status") or "")} for node in open_cards[:8]]
    if open_cards:
        return {"state": "working", "steps_total": len(cards), "steps_done": done,
                "since": started or int(detail.get("created_at") or 0),
                "label": "Руководитель работает: выполнено шагов %d из %d" % (done, len(cards)),
                "cards": short}
    waiting = [q for q in (detail.get("open_questions") or []) if isinstance(q, dict)
               and str(q.get("state") or "open") == "open" and not q.get("answered")]
    if waiting:
        return {"state": "waiting_human", "steps_total": len(cards) or 1, "steps_done": done,
                "since": int(detail.get("created_at") or 0),
                "label": "Работа ждёт вашего ответа: вопросов — %d" % len(waiting), "cards": []}
    return {"state": "idle", "steps_total": len(cards) or 1, "steps_done": len(cards),
            "since": int(detail.get("created_at") or 0),
            "label": "Работа не идёт", "cards": []}


__all__ = ["OWNER_ID", "DEFAULT_NAME", "DELIVERY_STATES", "OPEN_STATUSES", "owner_path",
           "owner", "set_owner", "journal_path", "record", "journal_map", "versions_of",
           "delivery_for", "attach", "activity_of"]
