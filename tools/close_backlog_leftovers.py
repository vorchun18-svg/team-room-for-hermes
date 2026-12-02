#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Хвосты закрытых задач: «закрыть как неактуальные» (W33 X3 §1).

Что делает
==========
В бэклоге комнаты (``state/<room>/backlog.json``) остаются пункты задач, которые
человек уже принял (заморозка) или убрал в архив. Такие пункты больше не ждут
ответа — приложение показывает их отдельной строкой ``closed_leftovers``
(«из закрытых задач: N · закрыть как неактуальные»), но в файле они по-прежнему
``open``. Инструмент проставляет им ``status="dismissed"`` — то же состояние, что
даёт кнопка «Не актуально», — и пишет отчёт «что закрыто».

* закрытая задача = принята человеком (``accepted.json``) ИЛИ карточка в архиве;
* трогаются только ``open``/``asked``: ``done`` и уже снятые не переписываются;
* рядом с файлом кладётся резервная копия ``backlog.json.bak-<unixtime>``;
* журнал комнаты не пишется: это разовая уборка данных, а не действие человека.

Безопасность
============
* По умолчанию — **dry-run**: ничего не пишется, только отчёт.
* ``--apply`` работает ТОЛЬКО с явным ``--data-dir``; боевой каталог данных
  (приметы: ``rooms.json`` + ``backups`` + ``stt-recordings``, либо
  ``TEAMROOM_LIVE_DATA``) отклоняется: к боевым данным применять НЕЛЬЗЯ.
* Доска читается как копия: ``sqlite3`` открывается в режиме ``mode=ro``.

    python tools/close_backlog_leftovers.py --data-dir C:/path/to/data --board-db C:/path/to/board.db
    python tools/close_backlog_leftovers.py --data-dir C:/path/to/data --board-db C:/path/to/board.db --apply
    python tools/close_backlog_leftovers.py --data-dir C:/path/to/data --room cafe --json

Только stdlib + свои модули (`server.statefiles`, `tools.cleanup_decision_echoes`).
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for _path in (str(ROOT), str(ROOT / "tools")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from cleanup_decision_echoes import is_live  # noqa: E402
from server import statefiles as sf  # noqa: E402

#: Статус пункта, который уже не ждёт человека: не переписываем.
LEFT_STATUSES = ("open", "asked")
#: Приметы закрытой задачи.
ARCHIVED = "archived"
KIND_RU = {"open_question": "вопрос", "future_question": "будущий вопрос",
           "decision": "решение", "next_step": "шаг"}


def _now() -> int:
    return int(time.time())


def load_rooms(data_dir: Path) -> list[tuple[str, Path]]:
    """Комнаты с бэклогом: из ``rooms.json``, иначе — по каталогам ``state/*``."""
    rooms: list[tuple[str, Path]] = []
    seen: set[str] = set()
    try:
        data = json.loads((data_dir / "rooms.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    for room in (data or {}).get("rooms") or [] if isinstance(data, dict) else []:
        if not isinstance(room, dict) or not room.get("id"):
            continue
        rid = str(room["id"])
        path = data_dir / "state" / rid / "backlog.json"
        if path.is_file():
            rooms.append((rid, path))
            seen.add(rid)
    for path in sorted((data_dir / "state").glob("*/backlog.json")):
        if path.parent.name not in seen:
            rooms.append((path.parent.name, path))
    return rooms


def accepted_ids(data_dir: Path, room_id: str) -> set[str]:
    """Принятые (замороженные) задачи комнаты — ``accepted.json`` как есть."""
    data = sf.read_json(data_dir / "state" / room_id / "accepted.json", None)
    if isinstance(data, dict):
        items = data.get("items") if isinstance(data.get("items"), list) else list(data)
    elif isinstance(data, list):
        items = data
    else:
        return set()
    out: set[str] = set()
    for item in items:
        if isinstance(item, dict):
            ident = str(item.get("root_id") or item.get("id") or item.get("request") or "")
        else:
            ident = str(item or "")
        if ident:
            out.add(ident)
    return out


def board_statuses(board_db: Path | None, roots: set[str]) -> dict[str, str]:
    """Статусы карточек по копии доски (только чтение). Нет доски — пусто."""
    if board_db is None or not Path(board_db).is_file() or not roots:
        return {}
    uri = "file:%s?mode=ro" % str(board_db).replace("\\", "/")
    try:
        con = sqlite3.connect(uri, uri=True)
    except sqlite3.Error:
        return {}
    out: dict[str, str] = {}
    try:
        con.row_factory = sqlite3.Row
        ids = sorted(roots)
        for start in range(0, len(ids), 400):
            chunk = ids[start:start + 400]
            marks = ", ".join("?" * len(chunk))
            for row in con.execute("SELECT id, status FROM tasks WHERE id IN (%s)" % marks, chunk):
                out[str(row["id"])] = str(row["status"] or "")
    except sqlite3.Error:
        return {}
    finally:
        con.close()
    return out


def closed_roots(data_dir: Path, room_id: str, statuses: dict[str, str],
                 source_roots: set[str]) -> dict[str, str]:
    """``{root: причина}`` — задачи, которые для «От вас нужно» уже закрыты."""
    out: dict[str, str] = {root: "задача принята вами" for root in accepted_ids(data_dir, room_id)}
    for root in source_roots:
        if str(statuses.get(root) or "").lower() == ARCHIVED:
            out.setdefault(root, "задача в архиве")
    return out


def plan_room(path: Path, closed: dict[str, str]) -> dict:
    """Что будет закрыто в одной комнате (ничего не пишет)."""
    data = sf.read_json(path, None)
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return {"path": str(path), "room": path.parent.name, "error": "backlog.json не прочитан",
                "total": 0, "changes": [], "open_left": 0}
    changes: list[dict] = []
    open_left = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        source = str(item.get("source_request") or "")
        if source in closed and str(item.get("status") or "") in LEFT_STATUSES:
            changes.append({"id": str(item.get("id") or ""), "kind": str(item.get("kind") or ""),
                            "text": str(item.get("text") or ""), "status": str(item.get("status") or ""),
                            "source_request": source, "why": closed[source]})
        elif source in closed:
            open_left += 1
    return {"path": str(path), "room": path.parent.name, "total": len(items),
            "changes": changes, "open_left": open_left}


def apply_room(path: Path, plan: dict) -> dict:
    """Применить план: резервная копия + атомарная запись."""
    if not plan.get("changes"):
        return {"path": str(path), "written": 0, "note": "нечего закрывать"}
    data = sf.read_json(path, None)
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return {"path": str(path), "written": 0, "error": "backlog.json не прочитан"}
    backup = path.with_name(path.name + ".bak-%d" % _now())
    try:
        backup.write_bytes(path.read_bytes())
    except OSError as exc:
        return {"path": str(path), "written": 0, "error": "резервная копия не создана: %s" % exc}
    wanted = {row["id"] for row in plan["changes"]}
    at = _now()
    written = 0
    for item in items:
        if not isinstance(item, dict) or str(item.get("id") or "") not in wanted:
            continue
        item["status"] = "dismissed"
        item["updated_at"] = at
        item["leftover_closed"] = {"at": at, "by": "close_backlog_leftovers", "why": "задача закрыта"}
        written += 1
    data["updated_at"] = at
    sf.write_json_atomic(path, data)
    return {"path": str(path), "written": written, "backup": str(backup)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Закрыть хвосты закрытых задач (принятые/архив). По умолчанию — dry-run.")
    parser.add_argument("--data-dir", default="", help="каталог данных копии (C:/…)")
    parser.add_argument("--board-db", default="", help="копия доски kanban.db (только чтение)")
    parser.add_argument("--room", default="", help="одна комната (по умолчанию все)")
    parser.add_argument("--apply", action="store_true", help="записать изменения")
    parser.add_argument("--json", action="store_true", help="отчёт в JSON")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir) if args.data_dir else (ROOT / "data")
    if args.apply:
        if not args.data_dir:
            print("ОТКАЗ: --apply требует явный --data-dir (каталог данных копии).", file=sys.stderr)
            return 2
        if is_live(data_dir):
            print("ОТКАЗ: %s — боевой каталог данных. Применять нельзя." % data_dir, file=sys.stderr)
            return 3
    if not (data_dir / "state").is_dir():
        print("Нет каталога %s — нечего смотреть." % (data_dir / "state"), file=sys.stderr)
        return 1
    rooms = load_rooms(data_dir)
    if args.room:
        rooms = [row for row in rooms if row[0] == args.room]
    board_db = Path(args.board_db) if args.board_db else None
    report = {"data_dir": str(data_dir), "board_db": str(board_db or ""),
              "mode": "apply" if args.apply else "dry-run", "rooms": []}
    for room_id, path in rooms:
        raw = sf.read_json(path, None)
        source_roots = {str(item.get("source_request")) for item in
                        ((raw or {}).get("items") or []) if isinstance(item, dict) and item.get("source_request")}
        statuses = board_statuses(board_db, source_roots)
        closed = closed_roots(data_dir, room_id, statuses, source_roots)
        plan = plan_room(path, closed)
        plan["closed_roots"] = {root: why for root, why in sorted(closed.items()) if root in source_roots}
        if args.apply and not plan.get("error"):
            plan["applied"] = apply_room(path, plan)
        report["rooms"].append(plan)
    total = sum(len(room.get("changes") or []) for room in report["rooms"])
    kinds: dict[str, int] = {}
    for room in report["rooms"]:
        for row in room.get("changes") or []:
            kinds[row["kind"]] = kinds.get(row["kind"], 0) + 1
    report["summary"] = {"rooms": len(report["rooms"]), "closed": total, "by_kind": kinds,
                         "note": "применено" if args.apply else "ничего не записано (dry-run)"}
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print("Хвосты закрытых задач (%s): %s" % (report["mode"], data_dir))
    if board_db:
        print("  доска (чтение): %s" % board_db)
    for room in report["rooms"]:
        if room.get("error"):
            print("  %s: %s" % (room.get("room"), room["error"]))
            continue
        print("  %s: пунктов %d, закрыто бы %d, закрытых задач %d"
              % (room.get("room"), int(room.get("total") or 0), len(room.get("changes") or []),
                 len(room.get("closed_roots") or {})))
        for row in room.get("changes") or []:
            print("    · [%s] %s — %s" % (KIND_RU.get(row["kind"], row["kind"]),
                                         str(row["text"])[:90], row["why"]))
        applied = room.get("applied") or {}
        if applied:
            print("    записано: %s (копия: %s)"
                  % (applied.get("written"), applied.get("backup") or applied.get("note") or applied.get("error")))
    print("Итого: комнат %d, пунктов %d — %s."
          % (report["summary"]["rooms"], report["summary"]["closed"], report["summary"]["note"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
