# -*- coding: utf-8 -*-
"""Видимый статус обновления сервера: «Обновление ждёт тишины: N мин».

Источник — файл ``<данные>/state/deploy-quiet.json``, который пишет
``tools/deploy_live.py`` в режиме ожидания/обновления. Сервер читает его
ТОЛЬКО на чтение и отдаёт в ``GET /api/health`` → ``deploy_quiet``; шапка
показывает строку, пока идёт ожидание.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

FILE_NAME = "deploy-quiet.json"
#: Сколько минут файл считается свежим, если в нём нет времени проверки.
FRESH_S = 30 * 60


def path_of(cfg) -> Path:
    data_dir = getattr(cfg, "data_dir", None)
    if data_dir is not None:
        return Path(data_dir) / "state" / FILE_NAME
    state_dir = getattr(cfg, "state_dir", None)
    if state_dir is not None:
        return Path(state_dir) / FILE_NAME
    return Path("data") / "state" / FILE_NAME


def _read(path: Path) -> dict:
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def status(cfg, *, now=None) -> dict:
    """``{present, waiting, state, minutes, text, ...}`` — готовый блок для health/шапки."""
    now = int(time.time() if now is None else now)
    path = path_of(cfg)
    data = _read(path) if path.is_file() else {}
    if not data:
        return {"present": False, "waiting": False, "state": "", "minutes": 0,
                "text": "", "file": str(path)}
    state = str(data.get("state") or "")
    last_check = _int(data.get("last_check") or data.get("at") or 0)
    total_minutes = _float(data.get("quiet_minutes") or data.get("minutes") or 0.0)
    quiet_seconds = _float(data.get("quiet_seconds") or 0.0)
    waiting_flag = data.get("waiting")
    if waiting_flag is None:
        waiting = state in ("started", "waiting", "busy") or bool(data.get("deploying"))
    else:
        waiting = bool(waiting_flag)
    fresh = (not last_check) or (now - last_check <= FRESH_S)
    waiting = bool(waiting and fresh)
    minutes = 0
    if waiting:
        remaining_s = max(0.0, total_minutes * 60.0 - quiet_seconds)
        minutes = max(1, int((remaining_s + 59.0) // 60.0)) if total_minutes > 0 else 0
    text = ("Обновление ждёт тишины: %d мин" % minutes) if waiting else ""
    return {
        "present": True,
        "waiting": waiting,
        "state": state,
        "minutes": minutes,
        "text": text,
        "deploying": bool(data.get("deploying") or state == "deploying"),
        "since": _int(data.get("since") or 0),
        "last_check": last_check,
        "quiet_minutes": total_minutes,
        "quiet_seconds": quiet_seconds,
        "file": str(path),
    }


def write(cfg, data: dict) -> Path:
    """Записать файл состояния (используют deploy_live/tools и тесты)."""
    path = path_of(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(data or {})
    payload.setdefault("last_check", int(time.time()))
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


__all__ = ["FILE_NAME", "path_of", "status", "write"]
