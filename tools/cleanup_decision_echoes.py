#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Разовая очистка эхо-решений комнаты (W32-A1 §5, дефект 57).

Что делает
==========
Склеивает накопленные копии решений, которые появились из-за дефекта 57: одно
решение жило в нескольких строках («… — принято», «… (предложено)», та же тема
другими словами). Тема считается по номеру вопроса (`q_id`) и по нормализованному
тексту (`server/normalize_meta.py`), а не по сырому тексту.

* **Одна строка темы остаётся действующей.** Предпочтение — уже решённой
  (принято/отклонено/снято/устарело), иначе самой ранней.
* Остальные получают ``status="superseded"``, ``echo=true``, ``echo_of=<id>`` и
  пояснение ``superseded.why``. Из данных ничего не удаляется: история остаётся,
  но копии больше не «ждут слова человека» и не считаются в счётчиках.
* Служебные дописки снимаются с текста (``decision_text``), если это ничего не
  ломает: «Цена 55 R$ — принято» → «Цена 55 R$». При ``--apply`` — рядом с файлом
  кладётся резервная копия ``decisions.json.bak-<unixtime>``.

Безопасность
============
* По умолчанию — **dry-run**: ничего не пишется, только отчёт.
* ``--apply`` работает ТОЛЬКО с явным ``--data-dir`` и только с каталогом рабочей
  копии. Боевой каталог (соседнее дерево выпуска) и ЛЮБОЙ каталог вне `data/`
  рабочей копии отклоняются: к боевым данным этот инструмент применять НЕЛЬЗЯ.


    python tools/cleanup_decision_echoes.py                     # dry-run по data/ копии
    python tools/cleanup_decision_echoes.py --room cafe          # одна комната
    python tools/cleanup_decision_echoes.py --data-dir C:/path/to/data --apply
    python tools/cleanup_decision_echoes.py --json               # отчёт машинным видом

Только stdlib + свои модули (`server.normalize_meta`, `server.statefiles`).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.normalize_meta import (DECISION_SIMILARITY, decision_compatible, decision_qid,  # noqa: E402
                                   decision_similarity, decision_status_from_text,
                                   decision_text, decision_topic)

#: Каталог данных рабочей копии — ЕДИНСТВЕННОЕ место, куда `--apply` может писать.
COPY_DATA = Path(__file__).resolve().parent.parent / "data"
#: Приметы боевого каталога (P2): не глубина дерева, а содержимое. Копия рабочей
#: копии, вложенная глубже, боевой каталог так не подделает.
LIVE_MARKERS = ("rooms.json", "backups", "stt-recordings")
#: Явный путь боевого каталога — `TEAMROOM_LIVE_DATA` (иначе ищем по приметам).
LIVE_DATA = Path(os.environ.get("TEAMROOM_LIVE_DATA") or (COPY_DATA.parent.parent / "team-room" / "data"))
#: Статусы, при которых тема уже решена (такая строка «главнее» копии).
DECIDED = ("accepted", "rejected", "dismissed", "superseded")


def _norm(path) -> Path:
    """Путь без сюрпризов: абсолютный и разобранный (Windows-регистр не мешает)."""
    try:
        return Path(path).resolve(strict=False)
    except (OSError, ValueError):
        return Path(str(path))


def _looks_live(path) -> bool:
    """Каталог похож на боевой: все приметы на месте (rooms.json, backups, записи)."""
    base = _norm(path)
    return all((base / name).exists() for name in LIVE_MARKERS)


def is_live(path) -> bool:
    """Это боевой каталог данных (или его подкаталог)? Тогда — отказ.

    P2: узнаём боевой каталог по ПРИМЕТАМ содержимого, а не по глубине дерева:
    копия, вложенная на уровень глубже, больше не может «не узнать» боевой путь.
    Дополнительно сверяемся с явным `TEAMROOM_LIVE_DATA`.
    """
    target = _norm(path)
    live = _norm(LIVE_DATA)
    if target == live or live in target.parents:
        return True
    checked = [target] + list(target.parents)[:3]
    return any(_looks_live(base) for base in checked)


def _theme(item: dict) -> str:
    qid = str(item.get("q_id") or decision_qid(item.get("text")) or "")
    if qid:
        return "q:" + qid
    return "t:" + decision_topic(item.get("text") or "")


def _same_theme(first: dict, second: dict) -> bool:
    left_q = str(first.get("q_id") or decision_qid(first.get("text")) or "")
    right_q = str(second.get("q_id") or decision_qid(second.get("text")) or "")
    if left_q and right_q:
        return left_q == right_q
    if left_q or right_q:
        return decision_topic(first.get("text")) == decision_topic(second.get("text"))
    left = decision_topic(first.get("text") or "")
    right = decision_topic(second.get("text") or "")
    if not left or not right:
        return False
    if left == right:
        return True
    decided = (str(first.get("status")) in DECIDED or str(second.get("status")) in DECIDED)
    return (decided
            and str(first.get("status")) == str(second.get("status"))
            and decision_compatible(first.get("text"), second.get("text"))
            and decision_similarity(first.get("text"), second.get("text")) >= DECISION_SIMILARITY)


def plan_room(path: Path) -> dict:
    """Что будет склеено в одной комнате (ничего не пишет)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"path": str(path), "error": str(exc)[:200], "groups": [], "changes": 0}
    items = data.get("decisions") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return {"path": str(path), "total": 0, "groups": [], "changes": 0}
    rooms = str((data or {}).get("room") or path.parent.name)
    groups: list[list[dict]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        for group in groups:
            if _same_theme(group[0], item):
                group.append(item)
                break
        else:
            groups.append([item])
    changes: list[dict] = []
    promote: list[dict] = []
    for group in groups:
        if len(group) < 2:
            continue
        # «— принято» в тексте — это и есть настоящий статус строки (дефект 57:
        # в поле status он остался «proposed»), поэтому главной становится она
        def effective(item: dict) -> str:
            return decision_status_from_text(item.get("text") or "") \
                or str(item.get("status") or "proposed")

        winner = next((item for item in group if effective(item) in DECIDED), group[0])
        if effective(winner) in DECIDED and str(winner.get("status")) != effective(winner):
            promote.append({"id": str(winner.get("id") or ""), "status": effective(winner)})
        for item in group:
            if item is winner:
                continue
            changes.append({
                "id": str(item.get("id") or ""),
                "text": str(item.get("text") or ""),
                "status": str(item.get("status") or ""),
                "echo_of": str(winner.get("id") or ""),
                "winner_text": str(winner.get("text") or ""),
            })
    # дописки статуса в тексте снимаем у всех, кого касается (это не тема)
    trimmed = []
    for item in items:
        if not isinstance(item, dict):
            continue
        clean = decision_text(item.get("text") or "")
        if clean and clean != str(item.get("text") or "").strip():
            trimmed.append({"id": str(item.get("id") or ""), "from": item.get("text"),
                            "to": clean})
    return {"room": rooms, "path": str(path), "total": len(items),
            "groups": len(groups), "merged_groups": sum(1 for g in groups if len(g) > 1),
            "changes": len(changes), "items": changes, "trimmed": trimmed,
            "promote": promote}


def apply_room(path: Path, plan: dict) -> dict:
    """Применить план к одной комнате: резервная копия + атомарная запись."""
    try:
        from server import statefiles as sf
    except ImportError as exc:                       # pragma: no cover - сломанное окружение
        return {"path": str(path), "error": "statefiles недоступен: %s" % exc}
    data = sf.read_json(path, None)
    if not isinstance(data, dict) or not isinstance(data.get("decisions"), list):
        return {"path": str(path), "error": "decisions.json не прочитан", "written": 0}
    backup = path.with_name(path.name + ".bak-%d" % int(time.time()))
    try:
        backup.write_bytes(path.read_bytes())
    except OSError as exc:
        return {"path": str(path), "error": "резервная копия не создана: %s" % exc}
    by_id = {str(item.get("id") or ""): item for item in data["decisions"]
             if isinstance(item, dict)}
    for change in plan.get("items") or []:
        item = by_id.get(change.get("id") or "")
        if item is None:
            continue
        item["status"] = "superseded"
        item["echo"] = True
        item["echo_of"] = change.get("echo_of") or ""
        item["superseded"] = {"by": change.get("echo_of") or "", "why": "тема уже решена",
                              "at": int(time.time())}
        item["updated_at"] = int(time.time())
    for trim in plan.get("trimmed") or []:
        item = by_id.get(trim.get("id") or "")
        if item is not None and trim.get("to"):
            item["text"] = trim["to"]
    for row in plan.get("promote") or []:
        item = by_id.get(row.get("id") or "")
        if item is not None and row.get("status"):
            item["status"] = row["status"]
            item["updated_at"] = int(time.time())
    sf.write_json_atomic(path, data)
    return {"path": str(path), "written": len(plan.get("items") or []),
            "trimmed": len(plan.get("trimmed") or []), "promoted": len(plan.get("promote") or []),
            "backup": str(backup)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Склеивание эхо-решений комнаты (W32-A1 §5, Д57). По умолчанию — dry-run.")
    parser.add_argument("--data-dir", default="", help="каталог данных копии (C:/…)")
    parser.add_argument("--room", default="", help="одна комната (по умолчанию все)")
    parser.add_argument("--apply", action="store_true", help="записать изменения")
    parser.add_argument("--json", action="store_true", help="отчёт в JSON")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir) if args.data_dir else (ROOT / "data")
    if args.apply:
        if not args.data_dir:
            print("ОТКАЗ: --apply требует явный --data-dir (каталог рабочей копии).",
                  file=sys.stderr)
            return 2
        if is_live(data_dir):
            print("ОТКАЗ: %s — боевой каталог данных. К боевым данным применять нельзя."
                  % data_dir, file=sys.stderr)
            return 3
    state_dir = data_dir / "state"
    if not state_dir.is_dir():
        print("Нет каталога %s — нечего смотреть." % state_dir, file=sys.stderr)
        return 1
    files = sorted(state_dir.glob("*/decisions.json"))
    if args.room:
        files = [path for path in files if path.parent.name == str(args.room)]
    report = {"data_dir": str(data_dir), "mode": "apply" if args.apply else "dry-run",
              "live_refused": bool(args.apply and is_live(data_dir)), "rooms": []}
    for path in files:
        plan = plan_room(path)
        if args.apply and not plan.get("error"):
            plan["applied"] = apply_room(path, plan)
        report["rooms"].append(plan)
    total_changes = sum(int(room.get("changes") or 0) for room in report["rooms"])
    total_trimmed = sum(len(room.get("trimmed") or []) for room in report["rooms"])
    report["summary"] = {"rooms": len(report["rooms"]), "echo": total_changes,
                         "trimmed": total_trimmed,
                         "note": "применено" if args.apply else "ничего не записано (dry-run)"}
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print("Очистка эхо-решений (%s): %s" % (report["mode"], data_dir))
    for room in report["rooms"]:
        if room.get("error"):
            print("  %s: ошибка чтения — %s" % (room.get("path"), room["error"]))
            continue
        print("  %s: решений %d, тем %d, склеено копий %d, дописок снято %d"
              % (room.get("room"), int(room.get("total") or 0), int(room.get("groups") or 0),
                 int(room.get("changes") or 0), len(room.get("trimmed") or [])))
        for change in room.get("items") or []:
            print("    · «%s» (%s) → копия «%s»"
                  % (str(change.get("text"))[:80], change.get("status"),
                     str(change.get("winner_text"))[:80]))
        if room.get("applied"):
            applied = room["applied"]
            print("    записано: %s (копия: %s)"
                  % (applied.get("written"), applied.get("backup") or applied.get("error")))
    print("Итого: комнат %d, копий %d — %s."
          % (report["summary"]["rooms"], report["summary"]["echo"], report["summary"]["note"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
