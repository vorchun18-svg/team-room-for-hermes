# -*- coding: utf-8 -*-
"""Почему исполнитель не запускается: готовность навыков и разбор падений (1.15.3).

Зачем
-----
Карточка ``review``-полосы всегда грузит навык ``sdlc-review``; у профиля без
него Hermes падает через секунды с ``ValueError: kanban_skills_unavailable``,
а приложение показывало кнопку «Повторить», которая крутила тот же цикл.
Здесь одно место, которое ЧИТАЕТ (ничего не пишет):

* какие навыки нужны исполнителю (``sdlc-review`` + ``tasks.skills`` его
  открытых карточек) — считает ``team_capabilities.skill_readiness``;
* остановилась ли карточка серией падений (``task_runs.outcome='crashed'``,
  ``task_events.kind='gave_up'``, счётчик ``consecutive_failures``);
* что говорит хвост журнала воркера ``profiles/<p>/logs/managed-worker.log``:
  ``ValueError: kanban_skills_unavailable`` → «у исполнителя нет нужного
  навыка», другой traceback → последняя строка исключения без секретов.

Публично: ``classify_log_tail``, ``diagnose_log``, ``failure_evidence``,
``attach_nodes``, ``readiness_for_detail``, ``diagnose_card``,
``blocked_not_ready``, ``ready_profiles``.
"""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

try:                                    # пакетный и «плоский» импорт
    from . import team_capabilities as caps_mod
except ImportError:                     # pragma: no cover
    import team_capabilities as caps_mod  # type: ignore

#: Минимум падений подряд, чтобы считать «исполнитель не запускается».
CRASH_MIN = 2
#: Итоги попытки, которые считаются падением (как в Hermes: crashed/gave_up).
FAIL_OUTCOMES = ("crashed", "gave_up", "failed")
#: Успешные итоги: после них серия падений начинается заново.
OK_OUTCOMES = ("completed", "done", "review_requested")
#: Заголовок пункта в «Вопросах и одобрениях».
TITLE = "Исполнитель не запускается"
#: Текст причины для известной поломки навыка (точная формулировка из задания).
MISSING_SKILL_REASON = "у исполнителя нет нужного навыка"
#: Причина, когда журнал не дал распознать исключение.
UNKNOWN_REASON = "причина не распознана — смотрите журнал исполнителя"
#: Кнопки пункта (одни на сервер, интерфейс и проверку «без тупиков»).
ACTIONS = (("reassign", "Передать другому исполнителю"),
           ("retry_after_fix", "Повторить после исправления"))
#: Статусы, при которых карточка уже не «висит открытой».
CLOSED_STATUSES = ("done", "archived", "cancelled", "accepted", "done_system")

_LOG_TAIL_BYTES = 131072


# --------------------------------------------------------------- журнал воркера

def worker_log_path(cfg, profile) -> Path:
    """Путь к журналу воркера профиля (только чтение)."""
    name = str(profile or "").strip()
    root = Path(getattr(cfg, "hermes_home", "") or ".")
    if name == "default":
        root_log = root / "logs" / "managed-worker.log"
        if root_log.is_file():
            return root_log
        return root / "profiles" / "default" / "logs" / "managed-worker.log"
    return root / "profiles" / name / "logs" / "managed-worker.log"


def _read_text_tail(path: Path, limit: int = _LOG_TAIL_BYTES) -> str:
    """Прочитать хвост файла, не поднимая исключений."""
    try:
        with open(path, "rb") as fh:
            try:
                fh.seek(0, 2)
                size = fh.tell()
                fh.seek(max(0, size - limit))
            except OSError:
                pass
            raw = fh.read()
    except (OSError, ValueError):
        return ""
    if not raw:
        return ""
    if b"\x00" in raw[: max(16, len(raw) // 4)]:
        try:
            return raw.decode("utf-16-le", errors="replace")
        except (UnicodeError, ValueError):
            pass
    return raw.decode("utf-8", errors="replace").replace("\x00", "")


_SECRET_PATTERNS = (
    (re.compile(r"\b(?:sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{10,}|gho_[A-Za-z0-9]{10,}"
                r"|github_pat_[A-Za-z0-9_]{10,}|xox[baprs]-[A-Za-z0-9-]{10,})"), "…"),
    (re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 …"),
    (re.compile(r"(?i)\b(api[_-]?key|token|secret|password|passwd|pwd|authorization)"
                r"(\s*[=:]\s*)([^\s,;\"']+)"), r"\1\2…"),
    (re.compile(r"\b[A-Fa-f0-9]{32,}\b"), "…"),
    (re.compile(r"\b[A-Za-z0-9+/]{40,}={0,2}\b"), "…"),
    (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b"), "…"),
)


def sanitize_line(text) -> str:
    """Убрать из строки ошибки секреты и длинные токены (без личных данных)."""
    value = " ".join(str(text or "").replace("\r", " ").replace("\n", " ").split())
    for pattern, repl in _SECRET_PATTERNS:
        value = pattern.sub(repl, value)
    value = value.strip()
    if len(value) > 300:
        value = value[:299].rstrip() + "…"
    return value


def _clean_log_lines(text) -> list:
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = []
    for line in raw.split("\n"):
        line = re.sub(r"^\[pid \d+\]\s*", "", line.strip()).strip()
        if line:
            lines.append(line)
    return lines


_EXC_LINE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Exit|Interrupt|"
                       r"Failure|Warning)?:\s*\S")
_SKIP_LINE = ("Traceback (most recent call last):", "File \"", "~~~", "^^^", "During handling",
              "The above exception was the direct cause")


def classify_log_tail(text) -> dict:
    """Классифицировать хвост журнала: ``{kind, reason, line}``.

    ``missing_skill`` — в хвосте есть ``ValueError: kanban_skills_unavailable``
    (причина «у исполнителя нет нужного навыка»); ``exception`` — другой
    traceback, причина = последняя строка исключения без секретов; ``unknown`` —
    распознать нечего.
    """
    raw = str(text or "")
    if "kanban_skills_unavailable" in raw:
        return {"kind": "missing_skill", "reason": MISSING_SKILL_REASON,
                "line": "ValueError: kanban_skills_unavailable"}
    lines = _clean_log_lines(raw)
    if not lines:
        return {"kind": "unknown", "reason": UNKNOWN_REASON, "line": ""}
    start = 0
    for index, line in enumerate(lines):
        if line.startswith("Traceback (most recent call last):"):
            start = index + 1
    tail = lines[start:]
    if start:
        for line in reversed(tail):
            if line.startswith(_SKIP_LINE):
                continue
            if _EXC_LINE.match(line):
                clean = sanitize_line(line)
                return {"kind": "exception", "reason": clean, "line": clean}
        for line in reversed(tail):
            if not line.startswith(_SKIP_LINE):
                clean = sanitize_line(line)
                return {"kind": "exception", "reason": clean, "line": clean}
    for line in reversed(lines):
        if not line.startswith(_SKIP_LINE) and _EXC_LINE.match(line):
            clean = sanitize_line(line)
            return {"kind": "exception", "reason": clean, "line": clean}
    return {"kind": "unknown", "reason": UNKNOWN_REASON, "line": ""}


def diagnose_log(cfg, profile) -> dict:
    """Разобрать хвост ``managed-worker.log`` профиля (только чтение)."""
    path = worker_log_path(cfg, profile)
    text = _read_text_tail(path)
    if not text:
        return {"kind": "unknown", "reason": UNKNOWN_REASON, "line": "", "found": False}
    result = classify_log_tail(text)
    result["found"] = True
    return result


# --------------------------------------------------------------- серия падений

def _run_outcome(run) -> str:
    if not isinstance(run, dict):
        return ""
    raw = str(run.get("outcome") or run.get("status") or "").strip().lower()
    if raw in ("crashed", "crash"):
        return "crashed"
    if raw in ("gave_up", "gaveup", "give_up", "gave-up"):
        return "gave_up"
    if raw in ("failed", "failure", "error"):
        return "failed"
    if raw in ("done", "completed", "ok", "success"):
        return "completed"
    if raw in ("review_requested", "review"):
        return "review_requested"
    return raw


def failure_evidence(task, runs, gave_up_count: int = 0) -> tuple:
    """``(hit, failures, limit)`` — остановилась ли карточка серией падений.

    Считается по последним попыткам (подряд идущие crashed/gave_up/failed),
    числу событий ``gave_up`` после последнего успеха и (если карточка стоит
    в паузе после срабатывания предохранителя) счётчику ``consecutive_failures``.
    """
    task = task if isinstance(task, dict) else {}
    limit_raw = task.get("max_retries")
    try:
        limit = int(limit_raw) if limit_raw is not None else 0
    except (TypeError, ValueError):
        limit = 0
    limit = limit if limit >= CRASH_MIN else CRASH_MIN
    streak = 0
    for run in reversed(list(runs or [])):
        if not isinstance(run, dict):
            continue
        if _run_outcome(run) in FAIL_OUTCOMES:
            streak += 1
            continue
        break
    try:
        consecutive = int(task.get("consecutive_failures") or 0)
    except (TypeError, ValueError):
        consecutive = 0
    last_error = bool(str(task.get("last_failure_error") or "").strip())
    failures = max(streak, int(gave_up_count or 0), consecutive if last_error else 0)
    return failures >= limit, failures, limit


def _gave_up_counts(con, ids, runs_by_id) -> dict:
    """Сколько событий ``gave_up`` у каждой карточки после последнего успеха."""
    ids = [str(i) for i in ids if i]
    if not ids or con is None:
        return {}
    marks = ",".join("?" * len(ids))
    try:
        rows = con.execute("SELECT task_id, created_at FROM task_events "
                           "WHERE kind = 'gave_up' AND task_id IN (%s)" % marks, ids).fetchall()
    except sqlite3.Error:
        return {}
    stamps: dict = {}
    for row in rows:
        try:
            tid, at = str(row[0] or ""), int(row[1] or 0)
        except (TypeError, ValueError):
            continue
        stamps.setdefault(tid, []).append(at)
    out: dict = {}
    for tid, values in stamps.items():
        last_ok = 0
        for run in runs_by_id.get(tid) or []:
            if _run_outcome(run) in OK_OUTCOMES:
                end = run.get("ended_at") or run.get("started_at") or 0
                try:
                    last_ok = max(last_ok, int(end or 0))
                except (TypeError, ValueError):
                    pass
        if last_ok:
            count = sum(1 for at in values if at > last_ok)
        else:
            count = len(values)
        if count:
            out[tid] = count
    return out


# --------------------------------------------------------------- готовность

def _candidate_profiles(cfg, room) -> list:
    """Кандидаты «передать другому исполнителю»: участники комнаты или все профили."""
    names: list = []
    if isinstance(room, dict):
        raw = [room.get("orchestrator"), room.get("critic")]
        raw += [m.get("profile") if isinstance(m, dict) else m for m in room.get("members") or []]
        for value in raw:
            name = str(value or "").strip()
            if name and name not in names:
                names.append(name)
        if names:
            return names
    root = Path(getattr(cfg, "hermes_home", "") or ".")
    try:
        if (root / "config.yaml").is_file():
            names.append("default")
    except OSError:
        pass
    try:
        for folder in sorted((root / "profiles").iterdir(), key=lambda p: p.name.lower()):
            if folder.is_dir() and (folder / "config.yaml").is_file() and folder.name not in names:
                names.append(folder.name)
    except OSError:
        pass
    return names


def ready_profiles(cfg, room, exclude: str = "", skills=None) -> list:
    """Профили с ``readiness.ok`` (для выпадающего списка «передать»)."""
    out: list = []
    for name in _candidate_profiles(cfg, room):
        if exclude and name == exclude:
            continue
        try:
            readiness = caps_mod.skill_readiness(cfg, name, skills or [])
        except Exception:                   # noqa: BLE001 - кандидат вторичен
            continue
        if not readiness.get("ok"):
            continue
        label = name
        try:
            info = caps_mod.read_profile(cfg, name) or {}
            label = str(info.get("label") or name)
        except Exception:                   # noqa: BLE001
            pass
        out.append({"profile": name, "label": label})
    return out


def _what_to_do(kind: str, readiness: dict) -> str:
    if kind == "missing_skill":
        if readiness.get("ok"):
            return ("Навык уже на месте — нажмите «Повторить после исправления» "
                    "или передайте карточку другому исполнителю.")
        how = str(readiness.get("how_to_fix") or "").strip()
        if how:
            return how + " Затем нажмите «Повторить после исправления» или передайте карточку другому исполнителю."
        return ("Скопируйте нужный навык в профиль исполнителя, затем нажмите "
                "«Повторить после исправления» или передайте карточку другому исполнителю.")
    if kind == "exception":
        return "Что делать: устраните причину или передайте карточку другому исполнителю."
    return "Что делать: посмотрите журнал исполнителя или передайте карточку другому исполнителю."


def _diagnose_parts(cfg, task, runs, gave_up_count, room=None) -> dict | None:
    """Собрать диагноз по строке карточки, попыткам и числу gave_up."""
    task = task if isinstance(task, dict) else {}
    assignee = str(task.get("assignee") or "").strip()
    if not assignee:
        return None
    hit, failures, limit = failure_evidence(task, runs, gave_up_count)
    if not hit:
        return None
    log_info = diagnose_log(cfg, assignee)
    skills = caps_mod.parse_skills(task.get("skills"))
    readiness = caps_mod.skill_readiness(cfg, assignee, skills)
    kind = str(log_info.get("kind") or "unknown")
    reason = str(log_info.get("reason") or UNKNOWN_REASON)
    ready = ready_profiles(cfg, room, exclude=assignee, skills=skills)
    return {
        "title": TITLE,
        "assignee": assignee,
        "kind": kind,
        "reason": reason,
        "exception": str(log_info.get("line") or ""),
        "failures": failures,
        "limit": limit,
        "skills": skills,
        "readiness": readiness,
        "what_to_do": _what_to_do(kind, readiness),
        "ready_profiles": ready,
        "actions": [{"id": ident, "label": label} for ident, label in ACTIONS],
        "card_id": str(task.get("id") or ""),
    }


def attach_nodes(cfg, board: str, con, nodes, ctx: dict, room=None) -> int:
    """Проставить ``node["executor_not_starting"]`` узлам, упавшим серией падений.

    Только чтение: попытки уже в узлах дерева, события ``gave_up`` — один запрос
    к переданному соединению. Возвращает число размеченных узлов.
    """
    tasks = (ctx or {}).get("tasks") or {}
    runs_by_id = {}
    candidates = []
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        if str(node.get("status") or "") not in ("blocked", "failed"):
            continue
        task = tasks.get(str(node.get("id") or "")) or {}
        if not (task.get("assignee") or node.get("assignee")):
            continue
        candidates.append(node)
        runs_by_id[str(node.get("id") or "")] = list(node.get("runs") or [])
    if not candidates:
        return 0
    gave = _gave_up_counts(con, [str(n.get("id") or "") for n in candidates], runs_by_id)
    marked = 0
    for node in candidates:
        tid = str(node.get("id") or "")
        task = tasks.get(tid) or {}
        if not str(task.get("assignee") or node.get("assignee") or "").strip():
            continue
        merged = dict(task)
        merged.setdefault("id", tid)
        diag = _diagnose_parts(cfg, merged, node.get("runs") or [], gave.get(tid, 0), room)
        if diag:
            node["executor_not_starting"] = diag
            marked += 1
    return marked


def readiness_for_detail(cfg, board: str, detail: dict, room=None) -> dict:
    """``{профиль: readiness}`` для исполнителей открытых карточек детали.

    Считается по открытым карточкам доски (``tasks.skills``) + обязательный
    ``sdlc-review``. Ставит карту в ``detail["executor_readiness"]`` и каждой
    карточке — её ``readiness``. Ничего не пишет.
    """
    if not isinstance(detail, dict):
        return {}
    cards = []
    for node in detail.get("tree") or []:
        if isinstance(node, dict):
            cards.append(node)
    for sub in detail.get("subtasks") or []:
        if isinstance(sub, dict):
            cards.append(sub)
    if detail.get("accepted") or detail.get("archived"):
        detail["executor_readiness"] = {}
        return {}
    tenant = ""
    if isinstance(room, dict):
        tenant = str(room.get("tenant") or "").strip()
    try:
        skills_map = caps_mod.open_card_skills(cfg, board, tenant or None)
    except Exception:                       # noqa: BLE001 - доска вторична
        skills_map = {}
    out: dict = {}
    for card in cards:
        status = str(card.get("status") or "").strip().lower()
        if status in CLOSED_STATUSES:
            continue
        assignee = str(card.get("assignee") or "").strip()
        if not assignee or assignee in out:
            continue
        try:
            out[assignee] = caps_mod.skill_readiness(cfg, assignee, skills_map.get(assignee) or [])
        except Exception:                   # noqa: BLE001
            continue
    detail["executor_readiness"] = out
    for card in cards:
        assignee = str(card.get("assignee") or "").strip()
        if assignee and assignee in out:
            card["readiness"] = out[assignee]
    return out


# --------------------------------------------------------------- чтение БД

def _open_db(cfg, board: str):
    try:
        db = Path(cfg.kanban_db(board))
        if not db.exists():
            return None
        return sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True, timeout=3)
    except (AttributeError, OSError, sqlite3.Error):
        return None


def diagnose_card(cfg, board: str, task_id: str, room=None) -> dict | None:
    """Диагноз одной карточки по доске (``mode=ro``). None — серии падений нет."""
    task_id = str(task_id or "").strip()
    if not task_id:
        return None
    con = _open_db(cfg, board)
    if con is None:
        return None
    try:
        con.row_factory = sqlite3.Row
        row = con.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            return None
        task = dict(row)
        runs = []
        try:
            runs = [dict(r) for r in con.execute(
                "SELECT id, status, outcome, error, started_at, ended_at FROM task_runs "
                "WHERE task_id = ? ORDER BY COALESCE(ended_at, started_at, 0), id",
                (task_id,)).fetchall()]
        except sqlite3.Error:
            runs = []
        gave = _gave_up_counts(con, [task_id], {task_id: runs}).get(task_id, 0)
        return _diagnose_parts(cfg, task, runs, gave, room)
    except sqlite3.Error:
        return None
    finally:
        try:
            con.close()
        except Exception:                   # noqa: BLE001
            pass


def blocked_not_ready(cfg, board: str, task_id: str, room=None) -> dict | None:
    """Диагноз, если карточка стоит в паузе «исполнитель не запускается» И профиль не готов."""
    con = _open_db(cfg, board)
    status = ""
    if con is not None:
        try:
            row = con.execute("SELECT status FROM tasks WHERE id = ?",
                              (str(task_id or ""),)).fetchone()
            status = str(row[0] or "") if row else ""
        except sqlite3.Error:
            status = ""
        finally:
            try:
                con.close()
            except Exception:               # noqa: BLE001
                pass
    if status and status not in ("blocked", "scheduled"):
        return None
    diag = diagnose_card(cfg, board, task_id, room)
    if diag and not (diag.get("readiness") or {}).get("ok"):
        return diag
    return None


def guard_message(diag: dict) -> str:
    """Честный текст отказа снимать блокировку, пока причина не устранена."""
    diag = diag if isinstance(diag, dict) else {}
    reason = str(diag.get("reason") or UNKNOWN_REASON)
    what = str(diag.get("what_to_do") or "")
    head = ("Карточка не разблокирована: исполнитель «%s» не запускается — %s."
            % (str(diag.get("assignee") or ""), reason))
    return (head + " " + what).strip()


__all__ = [
    "CRASH_MIN", "FAIL_OUTCOMES", "OK_OUTCOMES", "TITLE", "MISSING_SKILL_REASON",
    "UNKNOWN_REASON", "ACTIONS", "CLOSED_STATUSES", "worker_log_path",
    "sanitize_line", "classify_log_tail", "diagnose_log", "failure_evidence",
    "ready_profiles", "attach_nodes", "readiness_for_detail", "diagnose_card",
    "blocked_not_ready", "guard_message",
]
