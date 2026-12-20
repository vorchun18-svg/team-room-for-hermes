# -*- coding: utf-8 -*-
"""Стоп-кран петель (волна 40, 1.18.0, часть A2).

≥3 возврата/перезапуска карточки за окно (по умолчанию сутки) → карточка
ставится на паузу (`block`), а не возвращается в очередь «ready». `rate_limited`
— пауза с таймером, а не новый запуск без ожидания.

Модуль детерминированный: считает по `task_runs` (mode=ro) и ничего не выдумывает.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

try:  # пакетный и «плоский» импорт
    from . import statefiles as sf
except ImportError:  # pragma: no cover
    import statefiles as sf  # type: ignore

#: Сколько возвратов/неудач за окно считаем петлёй.
DEFAULT_LIMIT = 3
DEFAULT_WINDOW_S = 24 * 3600
STATE_FILE = "loops.json"
#: Исходы, которые считаются возвратом/перезапуском.
LOOP_OUTCOMES = ("reclaimed", "rate_limited", "crashed", "timed_out", "failed", "gave_up")
RATE_LIMIT_S = 600


def _ro(path) -> sqlite3.Connection:
    return sqlite3.connect("file:%s?mode=ro" % str(path).replace("\\", "/"),
                           uri=True, timeout=2.0)


def _int(value, default: int = 0) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return default


def _board_path(cfg, board: str):
    maker = getattr(cfg, "kanban_db", None)
    if callable(maker):
        try:
            return Path(maker(board))
        except Exception:  # noqa: BLE001
            return None
    return None


def count_loops(db_path, card_id: str, *, now=None, window_s: int = DEFAULT_WINDOW_S) -> dict:
    """Сколько возвратов/перезапусков у карточки за окно и когда был последний."""
    now = int(time.time() if now is None else now)
    since = now - int(window_s)
    out = {"card_id": str(card_id or ""), "count": 0, "rate_limited": 0,
           "last_at": 0, "last_outcome": "", "window_s": int(window_s), "events": []}
    if not card_id or not db_path or not Path(db_path).is_file():
        return out
    try:
        con = _ro(db_path)
    except sqlite3.Error:
        return out
    try:
        cols = {str(r[1]) for r in con.execute("PRAGMA table_info(task_runs)").fetchall()}
        wanted = [c for c in ("id", "outcome", "status", "started_at", "ended_at") if c in cols]
        if "task_id" not in cols:
            return out
        rows = con.execute(
            "SELECT %s FROM task_runs WHERE task_id = ? ORDER BY id" % ", ".join(wanted),
            (str(card_id),)).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        con.close()
    all_runs = [dict(zip(wanted, tuple(r))) for r in rows]
    for index, run in enumerate(all_runs):
        outcome = str(run.get("outcome") or run.get("status") or "").lower()
        at = _int(run.get("started_at") or run.get("ended_at"))
        if at and at < since:
            continue
        # повторный запуск (второй и далее) — тоже возврат/перезапуск
        is_loop = outcome in LOOP_OUTCOMES or index > 0
        if not is_loop:
            continue
        out["count"] += 1
        if outcome == "rate_limited":
            out["rate_limited"] += 1
        if at >= out["last_at"]:
            out["last_at"] = at
            out["last_outcome"] = outcome or ("repeat" if index > 0 else "")
        out["events"].append({"id": _int(run.get("id")), "outcome": outcome,
                              "repeat": index > 0, "at": at})
    return out


def should_block(db_path, card_id: str, *, now=None, limit: int = DEFAULT_LIMIT,
                 window_s: int = DEFAULT_WINDOW_S) -> dict:
    """Пора ли ставить стоп-кран: ``{block, reason, count, ...}``."""
    info = count_loops(db_path, card_id, now=now, window_s=window_s)
    limit = max(1, int(limit or DEFAULT_LIMIT))
    info["limit"] = limit
    info["block"] = info["count"] >= limit
    if info["block"]:
        info["reason"] = ("петля: %d возвратов/перезапусков за %d ч — карточка остановлена"
                          % (info["count"], int(window_s // 3600) or 1))
    else:
        info["reason"] = ""
    return info


def rate_limit_pause_until(db_path, card_id: str, *, now=None,
                           pause_s: int = RATE_LIMIT_S) -> dict:
    """Пауза с таймером для `rate_limited` (не новый запуск)."""
    now = int(time.time() if now is None else now)
    info = count_loops(db_path, card_id, now=now)
    last_rate = max([e["at"] for e in info.get("events") or []
                     if e.get("outcome") == "rate_limited"] or [0])
    if not last_rate:
        return {"paused": False, "until": 0, "minutes": 0}
    until = last_rate + int(pause_s)
    return {"paused": now < until, "until": until, "minutes": max(0, int((until - now + 59) // 60)),
            "reason": "лимит провайдера: пауза с таймером, не новый запуск"}


def _state_path(cfg, room_id: str) -> Path:
    base = getattr(cfg, "state_dir", None)
    if base is None:
        data_dir = getattr(cfg, "data_dir", None)
        base = Path(data_dir) / "state" if data_dir is not None else Path("data/state")
    return Path(base) / str(room_id or "") / STATE_FILE


def load_state(cfg, room_id: str) -> dict:
    try:
        data = sf.read_json(_state_path(cfg, room_id), {}) or {}
    except Exception:  # noqa: BLE001
        data = {}
    return data if isinstance(data, dict) else {}


def record_block(cfg, room_id: str, card_id: str, info: dict, *, now=None) -> dict:
    """Запомнить стоп-кран в состоянии комнаты (для диагностики/надзора)."""
    now = int(time.time() if now is None else now)
    data = load_state(cfg, room_id)
    cards = data.get("cards") if isinstance(data.get("cards"), dict) else {}
    entry = {"card_id": str(card_id), "at": now, "count": _int(info.get("count")),
             "limit": _int(info.get("limit")), "reason": str(info.get("reason") or ""),
             "outcome": str(info.get("last_outcome") or "")}
    cards[str(card_id)] = entry
    data["cards"] = cards
    data["updated_at"] = now
    try:
        path = _state_path(cfg, room_id)
        with sf.lock_for(path):
            path.parent.mkdir(parents=True, exist_ok=True)
            sf.write_json_atomic(path, data)
    except Exception:  # noqa: BLE001
        pass
    return entry


def blocked_cards(cfg, room_id: str) -> dict:
    data = load_state(cfg, room_id)
    return data.get("cards") if isinstance(data.get("cards"), dict) else {}


__all__ = ["DEFAULT_LIMIT", "DEFAULT_WINDOW_S", "LOOP_OUTCOMES", "RATE_LIMIT_S",
           "count_loops", "should_block", "rate_limit_pause_until", "load_state",
           "record_block", "blocked_cards"]
