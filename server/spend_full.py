# -*- coding: utf-8 -*-
"""Полный расход: работа, фон и потери раздельно (волна 40, 1.18.0, часть F).

Владелец видит в задаче $27–28, а по доске — $124.61. Здесь один детерминированный
расчёт по доске (`task_runs`, `task_events`, `tasks`, `task_links`) и существующему
учёту расхода (`state.db` профилей, `mode=ro`):

* три уровня цифр: задача (корень со всем деревом), комната, вся доска;
* для каждого — токены и стоимость отдельно;
* три группы: «Работа» (исполнение карточек плана), «Фон» (свод, уточнения, итоговая
  сверка, критика, доработка, разбор остановки, надзор, второе мнение, рецепты,
  названия, а также карточки вне дерева/без корня) и «Потери» (пустые запуски:
  reclaimed / rate_limited / blocked / crashed / timed_out / failed, запуски с нулём
  токенов и повторные запуски карточки сверх первого);
* работа + фон + потери = всего = сумма по моделям; расхождение показывается явно
  (`mismatch`);
* топ типов карточек по стоимости (для кнопки «Что тратит больше всего»).

Модуль ничего не меняет в доске/профилях и не вызывает моделей.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path

try:  # пакетный и «плоский» импорт
    from . import usage as usage_mod
except ImportError:  # pragma: no cover
    import usage as usage_mod  # type: ignore

#: 1.18.2: кэш строк расхода всей доски по отпечатку (max id доски + mtime state.db).
#: Раньше каждый GET детали/расхода/надзора заново читал все события доски и
#: открывал state.db на каждую сессию (N+1): 1,5–2 с на вызов на большой доске.
_ROWS_CACHE: dict = {}
_ROWS_LOCK = threading.Lock()
_ROWS_TTL = 30.0

#: Пустые/повторные исходы запуска → потеря.
EMPTY_OUTCOMES = ("reclaimed", "rate_limited", "blocked", "crashed", "timed_out",
                  "failed", "gave_up", "cancelled", "timeout", "aborted", "lost")
FUTILE_OUTCOMES = ("reclaimed", "rate_limited", "blocked", "crashed", "timed_out",
                   "failed", "gave_up", "cancelled")
TOKEN_KEYS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")

#: Типы карточек: машинный код и человеческое имя.
TYPE_RU = {
    "svod": "Обновление свода",
    "final_check": "Итоговая сверка с ТЗ",
    "critic": "Критика ответа",
    "revision": "Доработка ответа",
    "clarification": "Уточнение руководителю",
    "supervision": "Разбор остановки / надзор",
    "second_opinion": "Второе мнение",
    "recipe": "Рецепты / анализ задач",
    "title": "Названия",
    "work": "Исполнение",
    "other": "Прочее",
}
BACKGROUND_TYPES = ("svod", "final_check", "critic", "revision", "clarification",
                    "supervision", "second_opinion", "recipe", "title", "other")
GROUP_RU = {"work": "Работа", "background": "Фон", "losses": "Потери"}


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _num(value) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _one_line(text) -> str:
    return " ".join(str(text or "").split())


def card_type(title, idem_key="", role="") -> str:
    """Тип карточки по заголовку и ключу идемпотентности (без LLM)."""
    title = _one_line(title).lower()
    key = str(idem_key or "").lower()
    role = str(role or "").lower()
    if key.startswith("svod-") or title.startswith("обновление свода"):
        return "svod"
    if title.startswith("итоговая сверка") or key.startswith("final-check") or "final_check" in key:
        return "final_check"
    if key.startswith("critic-") or title.startswith("критика ответа"):
        return "critic"
    if key.startswith("revision-") or title.startswith("доработка ответа"):
        return "revision"
    if key.startswith("tr-note-") or title.startswith("уточнение от "):
        return "clarification"
    if title.startswith("разобрать остановку") or key.startswith("sup-"):
        return "supervision"
    if title.startswith("второе мнение") or key.startswith("so-"):
        return "second_opinion"
    if title.startswith("рецепт:") or title.startswith("анализ задач") or key.startswith("recipe-"):
        return "recipe"
    if "name" in role or "название" in title:
        return "title"
    if role in ("critic",):
        return "critic"
    return "work"


def group_of(kind: str, outside: bool = False) -> str:
    """Работа / фон. Всё вне дерева задачи и служебные типы — фон."""
    if outside:
        return "background"
    return "work" if str(kind) in ("work",) else "background"


def _board_path(cfg, board: str) -> Path | None:
    maker = getattr(cfg, "kanban_db", None)
    if callable(maker):
        try:
            return Path(maker(board))
        except Exception:  # noqa: BLE001
            return None
    return None


def _ro(path) -> sqlite3.Connection:
    return sqlite3.connect("file:%s?mode=ro" % str(path).replace("\\", "/"),
                           uri=True, timeout=2.0)


def _payload(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _bucket() -> dict:
    return {"tokens": 0, "cost_usd": 0.0, "calls": 0, "sessions": 0}


def _add(bucket: dict, tokens: int, cost: float, calls: int = 0, sessions: int = 1) -> None:
    bucket["tokens"] = _int(bucket.get("tokens")) + _int(tokens)
    bucket["cost_usd"] = round(_num(bucket.get("cost_usd")) + _num(cost), 6)
    bucket["calls"] = _int(bucket.get("calls")) + _int(calls)
    bucket["sessions"] = _int(bucket.get("sessions")) + _int(sessions)


def _share(part: int, total: int) -> float:
    return round(float(part) / float(total), 4) if total > 0 else 0.0


def _with_share(bucket: dict, total_tokens: int) -> dict:
    out = dict(bucket)
    out["share"] = _share(_int(bucket.get("tokens")), total_tokens)
    return out


def _empty_result() -> dict:
    empty = _bucket()
    total = {"tokens": 0, "cost_usd": 0.0, "calls": 0, "sessions": 0}
    return {
        "source": "none",
        "generated_at": int(time.time()),
        "total": dict(total, share=1.0 if total["tokens"] else 0.0),
        "split": {
            "work": _with_share(dict(empty), 0),
            "background": _with_share(dict(empty), 0),
            "losses": _with_share(dict(empty), 0),
        },
        "by_model": [],
        "by_type": [],
        "mismatch": False,
        "mismatch_text": "",
        "warnings": [],
    }


def _session_rows(cfg, board_path: Path, task_ids: list | None = None,
                  since: int = 0) -> tuple[list, dict]:
    """Сессии карточек: ``[{task_id, session_id, db, kind, tokens, cost_usd, calls, model}]``.

    Плюс метаданные карточек/запусков: ``{tasks, links, runs}``.
    """
    meta = {"tasks": {}, "links": [], "runs": {}, "order": []}
    if not board_path or not board_path.is_file():
        return [], meta
    try:
        con = _ro(board_path)
    except sqlite3.Error:
        return [], meta
    try:
        cols = {str(r[1]) for r in con.execute("PRAGMA table_info(tasks)").fetchall()}
        wanted = [c for c in ("id", "title", "tenant", "idempotency_key", "created_at",
                              "created_by") if c in cols]
        if "id" not in wanted:
            return [], meta
        marks = ""
        params: list = []
        if task_ids:
            marks = " WHERE id IN (%s)" % ",".join("?" for _ in task_ids)
            params = list(task_ids)
        for row in con.execute("SELECT %s FROM tasks%s" % (", ".join(wanted), marks),
                               params).fetchall():
            item = dict(zip(wanted, tuple(row)))
            item["id"] = str(item.get("id") or "")
            if item["id"]:
                meta["tasks"][item["id"]] = item
        try:
            for parent, child in con.execute(
                    "SELECT parent_id, child_id FROM task_links").fetchall():
                meta["links"].append((str(parent or ""), str(child or "")))
        except sqlite3.Error:
            pass
        run_cols = {str(r[1]) for r in con.execute("PRAGMA table_info(task_runs)").fetchall()}
        rwanted = [c for c in ("id", "task_id", "started_at", "ended_at", "status",
                               "outcome", "metadata") if c in run_cols]
        if "task_id" in rwanted:
            rmarks = ""
            rparams: list = []
            if task_ids:
                rmarks = " WHERE task_id IN (%s)" % ",".join("?" for _ in task_ids)
                rparams = list(task_ids)
            for row in con.execute(
                    "SELECT %s FROM task_runs%s ORDER BY id" % (", ".join(rwanted), rmarks),
                    rparams).fetchall():
                item = dict(zip(rwanted, tuple(row)))
                tid = str(item.get("task_id") or "")
                meta["runs"].setdefault(tid, []).append({
                    "id": _int(item.get("id")), "outcome": str(item.get("outcome") or "").lower(),
                    "status": str(item.get("status") or "").lower(),
                    "started_at": _int(item.get("started_at")),
                    "metadata": _payload(item.get("metadata")),
                })
        # события: сессии карточек
        events = []
        ecols = {str(r[1]) for r in con.execute("PRAGMA table_info(task_events)").fetchall()}
        if "task_id" in ecols and "payload" in ecols:
            emarks = ""
            eparams: list = []
            if task_ids:
                emarks = " WHERE task_id IN (%s)" % ",".join("?" for _ in task_ids)
                eparams = list(task_ids)
            try:
                for task_id, kind, payload in con.execute(
                        "SELECT task_id, kind, payload FROM task_events%s ORDER BY id" % emarks,
                        eparams).fetchall():
                    if str(kind or "") not in ("owner_admitted", "reclaimed", "model_override_set",
                                               "spawned", "started"):
                        continue
                    data = _payload(payload)
                    sid = str(data.get("session_id") or data.get("worker_session_id") or "")
                    if not sid:
                        continue
                    events.append({"task_id": str(task_id or ""), "kind": str(kind or ""),
                                   "session_id": sid, "db": str(data.get("db") or ""),
                                   "at": _int(data.get("started_at") or data.get("at"))})
            except sqlite3.Error:
                events = []
    except sqlite3.Error:
        return [], meta
    finally:
        try:
            con.close()
        except sqlite3.Error:
            pass
    if since:
        events = [e for e in events if not e.get("at") or e["at"] >= since]
    return events, meta


def _sessions_spend(events: list, meta: dict) -> list:
    """Соединить события сессий с токенами `state.db` и атрибуцией к запускам/карточкам.

    1.18.2: сессии одного ``state.db`` читаются одним запросом
    (``usage.session_usage_many``), а не открытием базы на каждую сессию.
    """
    rows = []
    seen = set()
    unique: list = []
    for event in events:
        sid = event.get("session_id") or ""
        if not sid or sid in seen:
            continue
        seen.add(sid)
        unique.append(event)
    by_db: dict = {}
    for event in unique:
        db = str(event.get("db") or "")
        if db:
            by_db.setdefault(db, []).append(str(event.get("session_id") or ""))
    usages: dict = {}
    many = getattr(usage_mod, "session_usage_many", None)
    for db, sids in by_db.items():
        found: dict = {}
        if callable(many):
            try:
                found = many(db, sids) or {}
            except Exception:               # noqa: BLE001 - расход вторичен
                found = {}
        else:                              # старый модуль без пакетного чтения
            for sid in sids:
                try:
                    one = usage_mod.session_usage(db, sid)
                except Exception:           # noqa: BLE001
                    one = None
                if one:
                    found[sid] = one
        usages[db] = found
    per_task_index: dict = {}
    for event in unique:
        sid = event.get("session_id") or ""
        usage_row = (usages.get(str(event.get("db") or "")) or {}).get(sid)
        if not usage_row:
            continue
        task_id = event.get("task_id") or ""
        task = meta["tasks"].get(task_id) or {}
        kind = card_type(task.get("title"), task.get("idempotency_key"))
        runs = list(meta["runs"].get(task_id) or [])
        index = per_task_index.get(task_id, 0)
        per_task_index[task_id] = index + 1
        run = runs[index] if index < len(runs) else (runs[-1] if runs else {})
        outcome = str(run.get("outcome") or run.get("status") or "").lower()
        tokens = sum(_int(usage_row.get(k)) for k in ("input", "cache_read", "cache_write", "output"))
        model = str(usage_row.get("model") or "")
        rows.append({
            "task_id": task_id,
            "title": str(task.get("title") or ""),
            "tenant": str(task.get("tenant") or ""),
            "kind": kind,
            "run_index": index,
            "outcome": outcome,
            "session_id": sid,
            "model": model,
            "tokens": tokens,
            "cost_usd": _num(usage_row.get("cost_usd")),
            "calls": _int(usage_row.get("calls")),
            "at": _int(event.get("at")),
        })
    return rows


def _board_mark(path: Path) -> str:
    """Отпечаток для кэша расхода: max id доски + mtime/размер state.db сессий."""
    parts: list = []
    try:
        con = _ro(path)
    except sqlite3.Error:
        return ""
    try:
        for query in ("SELECT COALESCE(MAX(id), 0) FROM task_events",
                      "SELECT COALESCE(MAX(id), 0) FROM task_runs",
                      "SELECT COALESCE(MAX(id), 0) FROM task_comments",
                      "SELECT COUNT(*) FROM tasks"):
            try:
                parts.append(int(con.execute(query).fetchone()[0] or 0))
            except sqlite3.Error:
                parts.append(0)
        dbs: set = set()
        try:
            rows = con.execute(
                "SELECT DISTINCT json_extract(payload, '$.db') FROM task_events "
                "WHERE kind IN ('owner_admitted', 'reclaimed')").fetchall()
            dbs = {str(r[0]) for r in rows if r and r[0]}
        except sqlite3.Error:
            try:
                for (payload,) in con.execute(
                        "SELECT payload FROM task_events "
                        "WHERE kind IN ('owner_admitted', 'reclaimed')").fetchall():
                    db = str(_payload(payload).get("db") or "")
                    if db:
                        dbs.add(db)
            except sqlite3.Error:
                dbs = set()
    finally:
        try:
            con.close()
        except sqlite3.Error:
            pass
    for db in sorted(dbs):
        try:
            info = Path(db).stat()
            parts.append((db, info.st_mtime_ns, info.st_size))
        except OSError:
            parts.append((db, 0, 0))
    return hashlib.sha1(json.dumps(parts, ensure_ascii=False, default=str)
                        .encode("utf-8")).hexdigest()[:16]


def _all_rows(cfg, board_path: Path, since: int = 0) -> list:
    """Строки расхода всей доски из кэша по отпечатку (1.18.2)."""
    if not board_path or not board_path.is_file():
        return []
    mark = _board_mark(board_path)
    key = str(board_path)
    now = time.time()
    rows = None
    with _ROWS_LOCK:
        hit = _ROWS_CACHE.get(key)
    if hit and mark and hit[0] == mark and now - hit[1] < _ROWS_TTL:
        rows = [dict(r) for r in hit[2]]
    if rows is None:
        events, meta = _session_rows(cfg, board_path, task_ids=None, since=0)
        rows = _sessions_spend(events, meta)
        with _ROWS_LOCK:
            if len(_ROWS_CACHE) >= 8:
                _ROWS_CACHE.clear()
            _ROWS_CACHE[key] = (mark, now, [dict(r) for r in rows])
    if since:
        rows = [r for r in rows if not r.get("at") or int(r.get("at") or 0) >= since]
    return rows


def _sum(rows: list) -> dict:
    total = _bucket()
    for row in rows:
        _add(total, row["tokens"], row["cost_usd"], row["calls"])
    return total


def _split_rows(rows: list, total_tokens: int, outside_ids: set | None = None) -> dict:
    work, background, losses = _bucket(), _bucket(), _bucket()
    outside_ids = outside_ids or set()
    for row in rows:
        tokens = _int(row.get("tokens"))
        outcome = str(row.get("outcome") or "").lower()
        is_loss = (row.get("run_index", 0) > 0 or tokens == 0 or outcome in EMPTY_OUTCOMES
                   or bool(row.get("repeat")))
        if is_loss:
            _add(losses, tokens, row.get("cost_usd"), row.get("calls"))
            continue
        group = group_of(row.get("kind"), outside=row.get("task_id") in outside_ids)
        if group == "work":
            _add(work, tokens, row.get("cost_usd"), row.get("calls"))
        else:
            _add(background, tokens, row.get("cost_usd"), row.get("calls"))
    return {
        "work": _with_share(work, total_tokens),
        "background": _with_share(background, total_tokens),
        "losses": _with_share(losses, total_tokens),
    }


def _models_of(rows: list, total_tokens: int) -> list:
    out: dict = {}
    for row in rows:
        model = str(row.get("model") or "—")
        slot = out.setdefault(model, {"model": model, "tokens": 0, "cost_usd": 0.0, "calls": 0})
        slot["tokens"] += _int(row.get("tokens"))
        slot["cost_usd"] = round(slot["cost_usd"] + _num(row.get("cost_usd")), 6)
        slot["calls"] += _int(row.get("calls"))
    result = []
    for slot in out.values():
        slot["share"] = _share(slot["tokens"], total_tokens)
        result.append(slot)
    result.sort(key=lambda r: (-r["cost_usd"], -r["tokens"], r["model"]))
    return result


def _types_of(rows: list) -> list:
    """Топ типов карточек: сколько карточек, токенов, денег и доля."""
    out: dict = {}
    for row in rows:
        kind = str(row.get("kind") or "work")
        slot = out.setdefault(kind, {"type": kind, "label": TYPE_RU.get(kind, kind),
                                     "cards": set(), "runs": 0, "tokens": 0,
                                     "cost_usd": 0.0, "loss_tokens": 0, "loss_cost_usd": 0.0})
        if row.get("task_id"):
            slot["cards"].add(row["task_id"])
        slot["runs"] += 1
        slot["tokens"] += _int(row.get("tokens"))
        slot["cost_usd"] = round(slot["cost_usd"] + _num(row.get("cost_usd")), 6)
        outcome = str(row.get("outcome") or "").lower()
        if row.get("run_index", 0) > 0 or _int(row.get("tokens")) == 0 or outcome in EMPTY_OUTCOMES:
            slot["loss_tokens"] += _int(row.get("tokens"))
            slot["loss_cost_usd"] = round(slot["loss_cost_usd"] + _num(row.get("cost_usd")), 6)
    total = sum(s["tokens"] for s in out.values()) or 0
    result = []
    for slot in out.values():
        slot["cards"] = len(slot["cards"])
        slot["share"] = _share(slot["tokens"], total)
        result.append(slot)
    result.sort(key=lambda s: (-s["cost_usd"], -s["tokens"], s["type"]))
    return result


def collect(cfg, board: str = "team", *, task_ids: list | None = None,
            since: int = 0, outside_ids: set | None = None) -> dict:
    """Посчитать расход по доске (или по выбранным карточкам). Ничего не пишет."""
    path = _board_path(cfg, board)
    if path is None or not path.is_file():
        return _empty_result()
    if task_ids:
        events, meta = _session_rows(cfg, path, task_ids=task_ids, since=since)
        rows = _sessions_spend(events, meta)
    else:
        rows = _all_rows(cfg, path, since=since)
    if not rows:
        result = _empty_result()
        result["source"] = "none"
        return result
    total = _sum(rows)
    tokens = _int(total["tokens"])
    split = _split_rows(rows, tokens, outside_ids=outside_ids)
    by_model = _models_of(rows, tokens)
    models_tokens = sum(_int(m["tokens"]) for m in by_model)
    models_cost = round(sum(_num(m["cost_usd"]) for m in by_model), 6)
    sum_parts = _int(split["work"]["tokens"]) + _int(split["background"]["tokens"]) \
        + _int(split["losses"]["tokens"])
    mismatch = bool(sum_parts != tokens or models_tokens != tokens
                    or abs(models_cost - _num(total["cost_usd"])) > 1e-6)
    mismatch_text = ""
    if mismatch:
        mismatch_text = ("Расхождение: всего %d ток. / $%.4f, части %d / $%.4f, по моделям %d / $%.4f"
                         % (tokens, _num(total["cost_usd"]), sum_parts,
                            _num(split["work"]["cost_usd"]) + _num(split["background"]["cost_usd"])
                            + _num(split["losses"]["cost_usd"]), models_tokens, models_cost))
    return {
        "source": "state.db",
        "generated_at": int(time.time()),
        "total": dict(total, share=1.0),
        "split": split,
        "by_model": by_model,
        "by_type": _types_of(rows),
        "mismatch": mismatch,
        "mismatch_text": mismatch_text,
        "warnings": [],
        "rows": len(rows),
    }


def _root_ids(meta: dict) -> dict:
    """Ребёнок → корень по связям доски (без догадок)."""
    parent = {child: par for par, child in meta.get("links") or []}
    out: dict = {}
    for tid in meta.get("tasks") or {}:
        cur, seen = tid, set()
        while parent.get(cur) and parent[cur] not in seen:
            seen.add(cur)
            cur = parent[cur]
        out[tid] = cur
    return out


def levels(cfg, board: str, rooms: list | None = None, *, room: dict | None = None,
           rid: str = "", card_ids: list | None = None) -> dict:
    """Три уровня цифр: задача (корень + дерево), комната, вся доска.

    Задача фильтруется по ``card_ids`` (дерево + служебные карточки запроса);
    комната — по ``tenant`` карточек; доска — все карточки.
    """
    path = _board_path(cfg, board)
    if path is None or not path.is_file():
        return {"task": _empty_result(), "room": _empty_result(), "board": _empty_result()}
    all_rows = _all_rows(cfg, path)

    def slice_rows(pred) -> dict:
        picked = [r for r in all_rows if pred(r)]
        if not picked:
            return _empty_result()
        total = _sum(picked)
        tokens = _int(total["tokens"])
        split = _split_rows(picked, tokens)
        return {"source": "state.db", "generated_at": int(time.time()),
                "total": dict(total, share=1.0), "split": split,
                "by_model": _models_of(picked, tokens), "by_type": _types_of(picked),
                "mismatch": False, "mismatch_text": "", "warnings": []}

    ids = {str(i) for i in (card_ids or []) if i}
    task = slice_rows(lambda r: r["task_id"] in ids) if ids else _empty_result()
    room_id = str((room or {}).get("id") or "") if isinstance(room, dict) else ""
    tenant = "room:%s" % room_id if room_id else ""
    room_view = slice_rows(lambda r: bool(tenant) and r.get("tenant") == tenant) if tenant \
        else _empty_result()
    board_view = slice_rows(lambda r: True)
    return {"task": task, "room": room_view, "board": board_view}


def enrich_usage(cfg, room, rid: str, payload: dict, detail=None, rec=None,
                 card_ids: list | None = None) -> dict:
    """Добавить к ответу `/api/requests/{rid}/usage` разбивку работа/фон/потери и уровни.

    Сумма работа + фон + потери обязана совпадать с ``payload.tokens``/``cost_usd``;
    если строки сессий не привязались к запускам — остаток честно попадает в «Работа»
    или «Фон» по типу карточки, а расхождение показывается в ``mismatch_text``.
    """
    if not isinstance(payload, dict):
        return payload
    tokens = payload.get("tokens") if isinstance(payload.get("tokens"), dict) else {}
    total_tokens = sum(_int(tokens.get(k)) for k in ("input", "cache_read", "cache_write", "output"))
    total_cost = round(_num(payload.get("cost_usd")), 6)
    board = str((room or {}).get("board") or "team") if isinstance(room, dict) else "team"
    ids = [str(i) for i in (card_ids or []) if i]
    if not ids:
        ids = usage_mod.card_ids(detail or {}, rec or {})
        for extra in (rec or {}).get("extra_cards") or []:
            if isinstance(extra, dict) and extra.get("id") and str(extra["id"]) not in ids:
                ids.append(str(extra["id"]))
    path = _board_path(cfg, board)
    rows: list = []
    meta: dict = {"tasks": {}, "links": [], "runs": {}, "order": []}
    if path and path.is_file() and ids:
        events, meta = _session_rows(cfg, path, task_ids=ids, since=0)
        rows = _sessions_spend(events, meta)
    if rows:
        sum_tokens = sum(_int(r["tokens"]) for r in rows)
        sum_cost = round(sum(_num(r["cost_usd"]) for r in rows), 6)
        split = _split_rows(rows, total_tokens or sum_tokens)
        if total_tokens and sum_tokens != total_tokens or abs(sum_cost - total_cost) > 1e-6:
            # остаток, не привязанный к запускам (старые сессии/без событий), — в «Фон»:
            # лучше показать, откуда расход, чем молча потерять.
            diff_tokens = max(0, total_tokens - sum_tokens)
            diff_cost = round(max(0.0, total_cost - sum_cost), 6)
            if diff_tokens or diff_cost:
                _add(split["background"], diff_tokens, diff_cost)
                split["background"]["share"] = _share(_int(split["background"]["tokens"]), total_tokens)
        by_type = _types_of(rows)
        by_model_rows = _models_of(rows, total_tokens or sum_tokens)
    else:
        split = _split_rows([], total_tokens)
        # Без привязки к запускам: все деньги — «Работа» (или фон, если карточка служ.)
        kind = card_type((detail or {}).get("title"), (detail or {}).get("idempotency_key"))
        group = "work" if kind == "work" else "background"
        _add(split[group], total_tokens, total_cost)
        split[group]["share"] = _share(total_tokens, total_tokens)
        by_type = []
        by_model_rows = []
    sum_parts = _int(split["work"]["tokens"]) + _int(split["background"]["tokens"]) \
        + _int(split["losses"]["tokens"])
    sum_cost_parts = round(_num(split["work"]["cost_usd"]) + _num(split["background"]["cost_usd"])
                           + _num(split["losses"]["cost_usd"]), 6)
    mismatch = bool(sum_parts != total_tokens or abs(sum_cost_parts - total_cost) > 1e-6)
    payload["split3"] = split
    payload["split3_total"] = {"tokens": total_tokens, "cost_usd": total_cost}
    payload["top_types"] = by_type
    payload["spend_types"] = by_type[:5]
    payload["mismatch"] = mismatch
    payload["mismatch_text"] = (
        "Расхождение: всего %d ток. / $%.4f, части %d / $%.4f"
        % (total_tokens, total_cost, sum_parts, sum_cost_parts)) if mismatch else ""
    # Уровни: задача, комната, вся доска. Для скорости переиспользуем уже собранные rows.
    levels_view = {"task": {
        "source": payload.get("source") or "state.db", "generated_at": int(time.time()),
        "total": {"tokens": total_tokens, "cost_usd": total_cost, "calls": _int(payload.get("calls")),
                  "share": 1.0},
        "split": split, "by_model": by_model_rows or payload.get("models") or [],
        "by_type": by_type, "mismatch": mismatch, "mismatch_text": payload["mismatch_text"],
        "warnings": [],
    }}
    try:
        full = levels(cfg, board, room=room)
        levels_view["room"] = full.get("room") or _empty_result()
        levels_view["board"] = full.get("board") or _empty_result()
    except Exception:  # noqa: BLE001 - уровни вторичны для страницы
        levels_view["room"] = _empty_result()
        levels_view["board"] = _empty_result()
    payload["levels"] = levels_view
    payload["total_line"] = "Всего: %d токенов, $%.2f" % (total_tokens, total_cost)
    return payload


def loss_share(cfg, board: str, *, tenant: str = "", since: int = 0) -> dict:
    """Доля потерь за окно (сутки): для надзора (порог 20 %, часть F/доп. владельца)."""
    path = _board_path(cfg, board)
    if path is None or not path.is_file():
        return {"available": False, "share": 0.0, "percent": 0.0, "tokens": 0,
                "loss_tokens": 0, "cost_usd": 0.0, "loss_cost_usd": 0.0, "top": []}
    rows = _all_rows(cfg, path, since=since)
    if tenant:
        rows = [r for r in rows if r.get("tenant") == tenant]
    if not rows:
        return {"available": False, "share": 0.0, "percent": 0.0, "tokens": 0,
                "loss_tokens": 0, "cost_usd": 0.0, "loss_cost_usd": 0.0, "top": []}
    total = _sum(rows)
    tokens = _int(total["tokens"])
    split = _split_rows(rows, tokens)
    share = _share(_int(split["losses"]["tokens"]), tokens)
    top = [t for t in _types_of(rows) if t.get("loss_tokens")][:3]
    return {
        "available": True,
        "share": share,
        "percent": int(round(share * 100.0)),
        "tokens": tokens,
        "loss_tokens": _int(split["losses"]["tokens"]),
        "cost_usd": _num(total["cost_usd"]),
        "loss_cost_usd": _num(split["losses"]["cost_usd"]),
        "top": top,
        "rows": len(rows),
    }


def report_text(view: dict) -> str:
    """Короткая строка отчёта для «Дежурств/Журнала» и блока «Расход»."""
    view = view if isinstance(view, dict) else {}
    total = view.get("total") or {}
    split = view.get("split") or {}

    def part(name):
        row = split.get(name) or {}
        return "%s %d ток. ($%.2f, %d %%)" % (
            GROUP_RU.get(name, name), _int(row.get("tokens")), _num(row.get("cost_usd")),
            int(round(_num(row.get("share")) * 100)))

    return "Всего: %d ток., $%.2f — %s; %s; %s" % (
        _int(total.get("tokens")), _num(total.get("cost_usd")),
        part("work"), part("background"), part("losses"))


__all__ = ["TYPE_RU", "BACKGROUND_TYPES", "GROUP_RU", "EMPTY_OUTCOMES", "card_type", "group_of",
           "collect", "levels", "enrich_usage", "loss_share", "report_text",
           "SpendRoutes", "ROUTES", "install_spend_routes"]

# --------------------------------------------------------------- HTTP (F) ---
import re as _re  # noqa: E402

ROUTES = [
    ("GET", r"/api/rooms/(?P<room_id>[A-Za-z0-9_-]+)/usage", "h_room_usage"),
    ("GET", r"/api/spend", "h_board_spend"),
    ("GET", r"/api/board/usage", "h_board_spend"),
]


class SpendRoutes:
    """1.18.0 (F): расход комнаты и всей доски — для «Дежурств/Журнала» и API."""

    def h_room_usage(self, query, body, room_id):
        room = self._room(room_id)
        board = str(room.get("board") or self.board or "team")
        views = levels(self.cfg, board, room=room)
        return 200, {"ok": True, "room": room_id, "board": board,
                     "room_view": views.get("room") or {},
                     "board_view": views.get("board") or {},
                     "report": report_text(views.get("room") or {}),
                     "board_report": report_text(views.get("board") or {}),
                     "generated_at": int(time.time())}, {"Cache-Control": "no-store"}

    def h_board_spend(self, query, body):
        board = str(self.board or "team")
        view = collect(self.cfg, board)
        return 200, {"ok": True, "board": board, "view": view,
                     "report": report_text(view),
                     "generated_at": int(time.time())}, {"Cache-Control": "no-store"}


def install_spend_routes(app_cls, routes: list) -> None:
    for name, value in vars(SpendRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        setattr(app_cls, name, value)
    existing = {(method, pattern.pattern if hasattr(pattern, "pattern") else pattern)
                for method, pattern, _handler in routes}
    for method, pattern, handler in ROUTES:
        if (method, pattern) in existing:
            continue
        routes.append((method, _re.compile(pattern), handler))
