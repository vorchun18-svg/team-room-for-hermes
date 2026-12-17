"""Прерванная работа (волна 38, K4 / Д113).

    GET  /api/rooms/<room>/interrupted  -> {count, items:[{root_id,title,cards,since}]}
    POST /api/requests/<rid>/resume     -> вернуть прерванные карточки в очередь

Что считается прерванной работой
--------------------------------
* карточки комнаты (``tenant = room:<id>``) в статусах ``running`` / ``claimed``,
  у которых процесс воркера не существует (``worker_pid`` мёртв) или признак
  жизни старше порога (``last_heartbeat_at`` старше 15 минут / истёк
  ``claim_expires``);
* карточки в статусе ``ready`` после разрыва — с ошибкой воркера/соединения
  в ``last_failure_error`` (``worker_lost``, ``EOFError``, «обрыв» и т. п.).

Всё считается ТОЛЬКО чтением доски (``mode=ro``). Ничего не запускается само:
возврат в очередь — только по кнопке ``POST /api/requests/<rid>/resume``,
штатным путём ``engine_write`` (``card_reclaim`` / ``retry``) с пометкой
«возобновление» и записью в журнал доставки. При старте сервера и в тике
сторожа — уведомление «Работа прервалась: N» (``notify``), без запуска работы.
"""
from __future__ import annotations

import os
import time

try:  # пакетный и «плоский» импорт
    from . import notify as notify_mod
    from . import statefiles as sf
    from .app_common import err
except ImportError:  # pragma: no cover
    import notify as notify_mod          # type: ignore
    import statefiles as sf              # type: ignore
    from app_common import err           # type: ignore

#: Сколько секунд «мёртвый» running без heartbeat считается оборванной работой.
STALE_AFTER_S = 15 * 60


def _room_id(room) -> str:
    return str((room or {}).get("id") or "") if isinstance(room, dict) else str(room or "")


def _board(room, cfg=None) -> str:
    value = str((room or {}).get("board") or "") if isinstance(room, dict) else ""
    return value or str(getattr(cfg, "board", "") or "team")


def _pid_alive(pid) -> bool:
    """Жив ли процесс (Windows/Posix), без исключений."""
    try:
        value = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    try:
        if os.name == "nt":
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, value)
            if not handle:
                return False
            code = ctypes.c_ulong(0)
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            kernel32.CloseHandle(handle)
            return bool(ok and code.value == 259)          # STILL_ACTIVE
        os.kill(value, 0)
        return True
    except Exception:  # noqa: BLE001
        return False


def _engine_read():
    try:
        from . import engine_read as mod
    except ImportError:  # pragma: no cover
        import engine_read as mod  # type: ignore
    return mod


def _registry():
    try:
        from . import registry as mod
    except ImportError:  # pragma: no cover
        import registry as mod  # type: ignore
    return mod


def _link_roots(cfg, board) -> dict:
    """``{card_id: root_id}`` по ``task_links`` вверх (для группировки по задачам)."""
    try:
        edges = _engine_read().board_links(cfg, board) or []
    except Exception:  # noqa: BLE001
        edges = []
    up: dict = {}
    for edge in edges:
        parent, child = str(edge.get("parent") or ""), str(edge.get("child") or "")
        if parent and child and child not in up:
            up[child] = parent
    ids = set()
    for edge in edges:
        if edge.get("parent"):
            ids.add(str(edge["parent"]))
        if edge.get("child"):
            ids.add(str(edge["child"]))
    out: dict = {}
    for tid in ids:
        cur, seen = tid, set()
        while cur in up and cur not in seen:
            seen.add(cur)
            cur = up[cur]
        out[tid] = cur
    return out


def _root_of(card_id: str, roots_map: dict, records: list) -> str:
    if card_id in roots_map:
        return roots_map[card_id]
    for rec in records or []:
        if isinstance(rec, dict) and rec.get("root_id") == card_id:
            return card_id
    return card_id


def _title_of(root_id: str, records: list, tasks: dict) -> str:
    for rec in records or []:
        if isinstance(rec, dict) and rec.get("root_id") == root_id:
            return str(rec.get("title") or "")
    task = tasks.get(root_id) or {}
    return str(task.get("title") or root_id)


def _is_ready_after_break(task: dict) -> bool:
    """``ready`` после разрыва: ошибка воркера/соединения в последней попытке."""
    if str(task.get("status") or "") != "ready":
        return False
    error = str(task.get("last_failure_error") or "").lower()
    markers = ("worker_lost", "worker lost", "eoferror", "eof", "connection", "оборва",
               "прерван", "lost connection", "disconnect")
    return any(marker in error for marker in markers)


def _interrupted_rows(cfg, room, now: int) -> list:
    board = _board(room, cfg)
    tenant = str((room or {}).get("tenant") or ("room:%s" % _room_id(room)))
    try:
        tasks = _engine_read().tasks_of_tenant(cfg, board, tenant, limit=1000) or []
    except Exception:  # noqa: BLE001
        return []
    try:
        records = _registry().list_requests(cfg, _room_id(room), limit=500) or []
    except Exception:  # noqa: BLE001
        records = []
    roots_map = _link_roots(cfg, board)
    # W38 крит-фикс: подзадачи проекта K2 (сироты вне task_links) группируем под
    # корнем проекта — иначе баннер «Работа прервалась» на странице задачи не виден.
    try:
        try:
            from . import projects as projects_mod
        except ImportError:  # pragma: no cover
            import projects as projects_mod  # type: ignore
        for rec in records or []:
            if not isinstance(rec, dict):
                continue
            kind = str(rec.get("kind") or "").lower()
            if kind in ("subtask", "service"):
                continue
            rid = str(rec.get("root_id") or "")
            if not rid:
                continue
            try:
                for sub in projects_mod.subtasks_for(cfg, room, rid) or []:
                    sid = str((sub or {}).get("id") or "")
                    if sid and sid not in roots_map:
                        roots_map[sid] = rid
            except Exception:  # noqa: BLE001 - группировка вторична
                continue
    except Exception:  # noqa: BLE001
        pass
    by_root: dict = {}
    task_by_id = {str(t.get("id")): t for t in tasks if isinstance(t, dict) and t.get("id")}
    for tid, task in task_by_id.items():
        status = str(task.get("status") or "")
        if status not in ("running", "claimed", "ready"):
            continue
        if status in ("running", "claimed"):
            beat = int(task.get("last_heartbeat_at") or 0)
            pid = task.get("worker_pid")
            pid_dead = False
            if pid is not None and str(pid) != "":
                pid_dead = not _pid_alive(pid)
            stale = bool(beat and now - beat > STALE_AFTER_S)
            if not stale and not beat and not pid_dead:
                expires = int(task.get("claim_expires") or 0)
                stale = bool(expires and expires < now)
            if not pid_dead and not stale:
                continue
            if stale:
                reason = "воркер не отвечает (нет признаков жизни)"
            else:
                reason = "процесс воркера завершился"
            # pid_dead честно: нет pid и нет heartbeat — процесс не подтверждён
            pid_dead = bool(pid_dead or (not pid and stale))
            since = int(task.get("started_at") or task.get("created_at") or 0) or None
            card = {"id": tid, "title": str(task.get("title") or ""),
                    "assignee": task.get("assignee") or "", "status": status,
                    "reason": reason, "last_heartbeat_at": beat or None,
                    "pid_dead": bool(pid_dead)}
        else:
            if not _is_ready_after_break(task):
                continue
            error = str(task.get("last_failure_error") or "")
            since = int(task.get("created_at") or 0) or None
            card = {"id": tid, "title": str(task.get("title") or ""),
                    "assignee": task.get("assignee") or "", "status": status,
                    "reason": ("очередь после обрыва: " + error[:120]) if error
                    else "очередь после обрыва",
                    "last_heartbeat_at": int(task.get("last_heartbeat_at") or 0) or None,
                    "pid_dead": True}
        root_id = _root_of(tid, roots_map, records)
        bucket = by_root.setdefault(root_id, {"root_id": root_id,
                                              "title": _title_of(root_id, records, task_by_id),
                                              "cards": [], "since": None})
        bucket["cards"].append(card)
        if since and (bucket["since"] is None or since < bucket["since"]):
            bucket["since"] = since
    items = []
    for root_id in sorted(by_root, key=lambda r: (by_root[r]["since"] or 0, r)):
        bucket = by_root[root_id]
        bucket["cards"].sort(key=lambda c: (c["status"], c["id"]))
        items.append(bucket)
    return items


def collect(cfg, room, now=None) -> dict:
    """``GET /api/rooms/<room>/interrupted`` (K4 / Д113) — только чтение доски."""
    now = int(time.time() if now is None else now)
    room = room if isinstance(room, dict) else {"id": str(room or "")}
    items = _interrupted_rows(cfg, room, now)
    count = sum(len(item["cards"]) for item in items)
    return {"count": count, "tasks": len(items), "items": items,
            "room": _room_id(room), "at": now}


def for_root(cfg, room, root_id: str, now=None) -> list:
    """Прерванные карточки одной задачи (для кнопки «Продолжить работу»)."""
    data = collect(cfg, room, now)
    root_id = str(root_id or "")
    for item in data["items"]:
        if str(item.get("root_id") or "") == root_id:
            return list(item.get("cards") or [])
    return []


def resume(cfg, room, root_id: str, *, now=None) -> dict:
    """``POST /api/requests/<rid>/resume``: вернуть прерванные карточки в очередь.

    Только по кнопке человека. Идемпотентно: если прерванного нет — ``resumed: []``.
    Каждое действие — штатным путём ``engine_write`` с пометкой «возобновление»;
    завершённые карточки не трогаем (без дублей уже сделанного).
    """
    room = room if isinstance(room, dict) else {"id": str(room or "")}
    room_id = _room_id(room)
    board = _board(room, cfg)
    root_id = str(root_id or "")
    if not room_id or not root_id:
        raise err(400, "Не передана комната или задача", code="bad_request")
    cards = for_root(cfg, room, root_id, now=now)
    try:
        from . import delivery as delivery_mod
    except ImportError:  # pragma: no cover
        import delivery as delivery_mod  # type: ignore
    try:
        from . import engine_write as engine
    except ImportError:  # pragma: no cover
        import engine_write as engine  # type: ignore
    resumed, failed = [], []
    for card in cards:
        cid = str(card.get("id") or "")
        if not cid:
            continue
        try:
            if str(card.get("status") or "") in ("running", "claimed"):
                engine.card_reclaim(cfg, board, cid, reason="возобновление после обрыва работы")
            else:
                engine.act(cfg, board, root_id, "retry", task_id=cid)
            resumed.append(cid)
        except Exception as exc:  # noqa: BLE001 - одна карточка не отменяет остальные
            failed.append({"id": cid, "error": str(exc)[:200]})
    if resumed:
        try:
            delivery_mod.record(cfg, root_id, "resume:%s" % (int(now or time.time())),
                                cards=resumed, kind="resume",
                                note="возобновление прерванной работы")
        except Exception:  # noqa: BLE001 - журнал вторичен
            pass
    return {"ok": True, "root_id": root_id, "resumed": resumed, "failed": failed,
            "count": len(resumed),
            "message": ("Возобновлено карточек: %d." % len(resumed)) if resumed
            else "Прерванной работы нет — всё уже в очереди."}


def notify_count(cfg, room, port=None, log=None, now=None) -> dict:
    """Уведомить «Работа прервалась: N» (при старте и в тике сторожа). Без запуска работы."""
    data = collect(cfg, room, now)
    count = int(data.get("count") or 0)
    if not count:
        return {"sent": 0, "count": 0}
    facts = [{"kind": "interrupted", "room": _room_id(room),
              "room_name": (room or {}).get("title") or _room_id(room),
              "count": count, "roots": [i["root_id"] for i in data["items"]][:5]}]
    try:
        res = notify_mod.tick(cfg, facts, port=port, log=log) or {}
    except Exception:  # noqa: BLE001
        res = {}
    return {"sent": int(res.get("sent") or 0), "count": count}


def startup_notice(cfg, rooms_list, port=None, log=None) -> dict:
    """Уведомления при старте сервера: по одной строке «Работа прервалась: N» на комнату."""
    total = 0
    for room in rooms_list or []:
        if not isinstance(room, dict) or room.get("archived"):
            continue
        try:
            got = notify_count(cfg, room, port=port, log=log)
            total += int(got.get("sent") or 0)
        except Exception:  # noqa: BLE001
            continue
    return {"sent": total}


__all__ = ["STALE_AFTER_S", "collect", "for_root", "resume", "notify_count", "startup_notice"]
