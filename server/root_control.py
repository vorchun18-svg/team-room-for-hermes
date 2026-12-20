# -*- coding: utf-8 -*-
"""Пауза и пуск задачи (волна 40, 1.18.0, часть B).

Одна кнопка у задачи: «Пауза» останавливает ВСЮ работу корня — карточки в работе
штатно останавливаются (с сохранением папки/прогресса), новые не создаются
(свод, уточнения, сверки, надзор, автозапуски); «Пуск» возвращает остановленное
в очередь той же механикой, что «Продолжить работу» после обрыва. Состояние
хранится в ``<данные>/state/<комната>/root_control.json`` и переживает
перезапуск сервера. В доску пишет только штатный ``engine_write``.
"""
from __future__ import annotations

import time
from pathlib import Path

try:  # пакетный и «плоский» импорт
    from . import statefiles as sf
except ImportError:  # pragma: no cover
    import statefiles as sf  # type: ignore

STATE_FILE = "root_control.json"
ACTIVE_STATUSES = ("running", "claimed", "working", "ready", "todo", "queued", "triage")
ACTION_PAUSE = "pause_root"
ACTION_START = "start_root"


class RootControlError(Exception):
    def __init__(self, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.code = str(code or "bad_request")
        self.message = str(message)
        self.detail = dict(detail or {})


def _room_id(room) -> str:
    if isinstance(room, dict):
        return str(room.get("id") or room.get("room_id") or "")
    return str(room or "")


def _board(room, cfg=None) -> str:
    value = str((room or {}).get("board") or "") if isinstance(room, dict) else ""
    return value or str(getattr(cfg, "board", "") or "team")


def state_path(cfg, room) -> Path:
    base = getattr(cfg, "state_dir", None)
    if base is None:
        data_dir = getattr(cfg, "data_dir", None)
        base = Path(data_dir) / "state" if data_dir is not None else Path("data/state")
    return Path(base) / _room_id(room) / STATE_FILE


def load_state(cfg, room) -> dict:
    data = {}
    try:
        data = sf.read_json(state_path(cfg, room), {}) or {}
    except Exception:  # noqa: BLE001 - состояние вторично
        data = {}
    roots = data.get("roots") if isinstance(data, dict) and isinstance(data.get("roots"), dict) else {}
    return {"room": _room_id(room), "roots": {str(k): dict(v) for k, v in roots.items()
                                              if isinstance(v, dict)}}


def save_state(cfg, room, state: dict) -> None:
    room_id = _room_id(room)
    if not room_id:
        return
    state = dict(state or {})
    state["room"] = room_id
    state["updated_at"] = int(time.time())
    path = state_path(cfg, room)
    try:
        with sf.lock_for(path):
            path.parent.mkdir(parents=True, exist_ok=True)
            sf.write_json_atomic(path, state)
    except Exception:  # noqa: BLE001 - пауза вторична
        pass


def pause_info(cfg, room, rid: str) -> dict:
    rid = str(rid or "")
    node = (load_state(cfg, room).get("roots") or {}).get(rid) or {}
    paused = bool(node.get("paused"))
    return {
        "paused": paused,
        "at": int(node.get("at") or 0),
        "by": str(node.get("by") or ""),
        "reason": str(node.get("reason") or ""),
        "stopped": list(node.get("stopped") or []),
        "text": "Пауза" if paused else "Работа идёт",
        "actions": [
            {"id": ACTION_START if paused else ACTION_PAUSE,
             "label": "Пуск" if paused else "Пауза",
             "kind": "start" if paused else "pause"}
        ],
        "action": ACTION_START if paused else ACTION_PAUSE,
        "label": "Пуск" if paused else "Пауза",
    }


def is_paused(cfg, room, rid: str) -> bool:
    if cfg is None:
        return False
    rid = str(rid or "")
    if not rid:
        return False
    try:
        node = (load_state(cfg, room).get("roots") or {}).get(rid) or {}
        return bool(node.get("paused"))
    except Exception:  # noqa: BLE001
        return False


def _active_nodes(detail: dict, rid: str) -> list:
    out = []
    for node in (detail or {}).get("tree") or []:
        if not isinstance(node, dict):
            continue
        cid = str(node.get("id") or "")
        if not cid or cid == str(rid):
            continue
        status = str(node.get("status") or "").strip().lower()
        if status in ACTIVE_STATUSES:
            out.append(cid)
    for node in (detail or {}).get("subtasks") or []:
        if not isinstance(node, dict):
            continue
        cid = str(node.get("id") or "")
        if not cid or cid == str(rid) or cid in out:
            continue
        status = str(node.get("status") or "").strip().lower()
        if status in ACTIVE_STATUSES:
            out.append(cid)
    return out


def _call_engine(engine, action: str, cfg, board: str, cid: str, reason: str) -> tuple:
    if engine is None:
        return False, "движок не передан"
    fn = getattr(engine, f"card_{action}", None)
    if not callable(fn):
        return False, "движок не умеет %s" % action
    try:
        res = fn(cfg, board, cid, reason=reason) or {}
    except Exception as exc:  # noqa: BLE001 - одна карточка не валит паузу
        return False, str(exc)[:160]
    ok = bool(res.get("ok", True)) if isinstance(res, dict) else bool(res)
    detail = ""
    if isinstance(res, dict):
        detail = str(res.get("message") or res.get("status") or res.get("error") or "")
    return ok, detail or ("готово" if ok else "не удалось")


def pause_root(cfg, room, rid: str, *, detail=None, engine=None, now=None,
               by: str = "owner", reason: str = "") -> dict:
    """Поставить корень на паузу: остановить карточки в работе, запомнить паузу."""
    rid = str(rid or "").strip()
    if not rid:
        raise RootControlError("bad_request", "Нужен номер задачи")
    now = int(time.time() if now is None else now)
    detail = detail if isinstance(detail, dict) else {}
    active = _active_nodes(detail, rid)
    stopped, failures = [], []
    for cid in active:
        ok, info = _call_engine(engine, "stop", cfg, _board(room, cfg), cid,
                                "пауза задачи: работа остановлена, прогресс сохранён")
        if ok:
            stopped.append(cid)
        else:
            failures.append({"id": cid, "error": info})
    state = load_state(cfg, room)
    state["roots"][rid] = {
        "paused": True, "at": now, "by": str(by or "owner"), "reason": str(reason or "")[:200],
        "stopped": stopped, "active": active, "failures": failures,
    }
    save_state(cfg, room, state)
    return {"ok": True, "action": ACTION_PAUSE, "root_id": rid, "paused": True,
            "stopped": stopped, "failed": failures, "at": now,
            "message": "Задача на паузе: новые карточки не создаются, работа остановлена."
            if not failures else
            "Задача на паузе; не все карточки удалось остановить (%d)." % len(failures)}


def resume_root(cfg, room, rid: str, *, detail=None, engine=None, now=None,
                by: str = "owner") -> dict:
    """«Пуск»: снять паузу и вернуть остановленное в очередь (как после обрыва)."""
    rid = str(rid or "").strip()
    if not rid:
        raise RootControlError("bad_request", "Нужен номер задачи")
    now = int(time.time() if now is None else now)
    state = load_state(cfg, room)
    node = dict(state["roots"].get(rid) or {})
    stopped = list(node.get("stopped") or [])
    resumed, failures = [], []
    for cid in stopped:
        ok, info = _call_engine(engine, "resume", cfg, _board(room, cfg), cid,
                                "задача продолжена: вернуть в очередь")
        if ok:
            resumed.append(cid)
        else:
            failures.append({"id": cid, "error": info})
    # карточка, которая ещё в работе на момент «Пуск», тоже возвращается
    for cid in _active_nodes(detail or {}, rid):
        if cid in resumed:
            continue
        ok, info = _call_engine(engine, "resume", cfg, _board(room, cfg), cid,
                                "задача продолжена: вернуть в очередь")
        if ok:
            resumed.append(cid)
    state["roots"][rid] = {"paused": False, "at": now, "by": str(by or "owner"),
                           "resumed": resumed, "failures": failures}
    save_state(cfg, room, state)
    return {"ok": True, "action": ACTION_START, "root_id": rid, "paused": False,
            "resumed": resumed, "failed": failures, "at": now,
            "message": "Работа продолжена: остановленные карточки возвращены в очередь."
            if not failures else
            "Работа продолжена; часть карточек не удалось вернуть (%d)." % len(failures)}


def decorate(cfg, room, rid: str, detail: dict) -> dict:
    """Поле ``paused`` в детали задачи (шапка и кнопка «Пауза / Пуск»)."""
    if not isinstance(detail, dict):
        return {}
    info = pause_info(cfg, room, rid)
    detail["paused"] = info
    detail["root_paused"] = bool(info.get("paused"))
    return info


def paused_roots(cfg, rooms=None) -> list:
    """Список корней на паузе (для дежурства/деплоя)."""
    out = []
    rooms = rooms if isinstance(rooms, list) else []
    for room in rooms:
        if not isinstance(room, dict):
            continue
        try:
            state = load_state(cfg, room)
        except Exception:  # noqa: BLE001
            continue
        for rid, node in (state.get("roots") or {}).items():
            if isinstance(node, dict) and node.get("paused"):
                out.append({"room": _room_id(room), "root_id": rid,
                            "at": int(node.get("at") or 0)})
    return out


__all__ = ["STATE_FILE", "ACTION_PAUSE", "ACTION_START", "RootControlError", "state_path",
           "load_state", "save_state", "pause_info", "is_paused", "pause_root",
           "resume_root", "decorate", "paused_roots"]
