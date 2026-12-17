"""Канбан стадий задачи комнаты (W30-D1): «Новая → … → Принята».

Контракт §3 (``docs/WAVE30-PACKAGES.md``)::

    GET /api/rooms/{room}/tasks
    → {"tasks":[{id,title,stage,status,assignee,steps_done,steps_total,
                 needs_you:{count,blocking},accepted,parent_id,children_count,
                 updated_at,summary_short}],
       "columns":["new","working","needs_you","review","done_system","accepted"],
       "counts":{…}}

Стадия считается из того, что уже есть: статус корня на доске, флаг принятия
(``server/passports.py``), открытые пункты «ждёт вас» (тот же расчёт, что на
странице запроса) и связи «задача → подзадачи» из ``data/state/<room>/projects.json``.
Моделей не зовёт и ничего не пишет: это чистый слой чтения, поэтому его можно
тестировать на словарях.

Почему ``failed`` — это «Ждёт вас»: упавшая задача не идёт сама, у неё есть
кнопка «Повторить». Отдельной колонки «Ошибка» в контракте нет, и «без тупиков»
важнее косметики: карточка попадает туда, где человек её увидит и нажмёт.
"""
from __future__ import annotations

import time
from pathlib import Path

try:  # пакетный и «плоский» импорт
    from . import statefiles as _sf
except ImportError:  # pragma: no cover
    import statefiles as _sf        # type: ignore

#: Колонки доски в порядке показа (контракт W31). ``archived`` — вне колонок.
COLUMNS = ["new", "working", "review", "done"]
#: Прежнее имя (пакеты волны 30 ещё импортируют STAGES).
STAGES = tuple(COLUMNS)
ARCHIVED = "archived"
#: Русские подписи (клиент их и рисует; сервер отдаёт id — один словарь на всех).
STAGE_RU = {"new": "Новая", "working": "В работе", "review": "На проверке",
            "done": "Готово", "archived": "В архиве"}
#: Что значит колонка — для пустых колонок («зачем экран + что делать»).
STAGE_HINTS = {
    "new": "Задача поставлена и ждёт, пока руководитель её разложит.",
    "working": "Агенты работают. Метка «Ждёт вас» — есть открытые вопросы.",
    "review": "Работа закончена или проверяется — посмотрите и примите.",
    "done": "Принято вами: заморожено, итог в памяти комнаты.",
    "archived": "Убрано как неактуальное (раздел «Архив»).",
}
#: Статусы доски → колонка (до поправок на принятие и открытые пункты).
STATUS_COLUMN = {
    "triage": "new", "queued": "new", "todo": "new", "ready": "new", "scheduled": "new",
    "running": "working", "working": "working",
    "needs_you": "working", "blocked": "working", "failed": "working",
    "review": "review", "reviewing": "review", "synthesizing": "review",
    "done": "review",
    "archived": ARCHIVED,
}
#: Прежнее имя того же словаря (его зовут пакеты волны 30 и их тесты).
STATUS_STAGE = STATUS_COLUMN
#: Файл связей «задача → подзадачи» (пишет пакет B, читаем терпимо).
PROJECTS_FILE = "projects.json"
#: Файл «возвращена в работу» (W31-A1): принятую задачу человек вернул в работу,
#: а на доске корень всё ещё `done` (канбан не умеет переоткрыть готовую
#: карточку). Пока метка жива, карточка стоит в «В работе» — это намерение
#: человека; метка снимается, когда задачу принимают снова.
WORK_FILE = "board_work.json"
#: Файл «отправлена на проверку вручную» (W38 K1): владелец сам перевёл задачу
#: working → review, пока условия автоматического «На проверке» не выполнены.
REVIEW_FILE = "board_review.json"
SUMMARY_SHORT_MAX = 200
#: Переходы действия `move` (контракт W31). Остальное — ошибка человека.
MOVES = {"new": (), "working": ("review",), "review": ("done", "working"),
         "done": ("working",)}
#: Статусы доски, которые ещё не означали начала работы (колонка «Новая»).
_NEW_STATUSES = ("triage", "queued", "todo", "ready", "scheduled")


def stage_of(status, *, accepted: bool = False, archived: bool = False,
             blocking: int = 0) -> str:
    """Колонка задачи по статусу, принятию и числу БЛОКИРУЮЩИХ пунктов.

    Порядок важен: архив и принятие — полная заморозка, они выше любых статусов.
    Блокирующий пункт больше НЕ выносит карточку в отдельную колонку (колонки
    «Ждёт вас» нет с W31): работа стоит на месте, а карточка остаётся «В работе»
    с меткой — иначе задача прыгала бы между колонками на каждом вопросе.
    Параметр ``blocking`` оставлен: им пользуются вызовы, которым нужно знать,
    блокирует ли пункт работу, и тесты волны 30.
    """
    if archived or str(status or "").strip().lower() == "archived":
        return ARCHIVED
    if accepted:
        return "done"
    column = STATUS_COLUMN.get(str(status or "").strip().lower(), "new")
    if column == "new" and int(blocking or 0) > 0:
        return "working"          # ждёт человека — это уже работа, а не очередь
    return column


def links(cfg, room_id) -> dict:
    """``{root_id: {parent, children[]}}`` из ``data/state/<room>/projects.json``.

    Файл пишет пакет «проект → подзадачи» (B). Читаем терпимо: нет файла, битый
    JSON, чужая форма — «связей нет», а не ошибка страницы.
    """
    room_id = str(room_id or "")
    if not room_id:
        return {}
    base = Path(getattr(cfg, "state_dir", Path(getattr(cfg, "data_dir", ".")) / "state"))
    data, _info = _sf.read_json_doc(base / room_id / PROJECTS_FILE, None)
    raw = data if isinstance(data, dict) else {}
    if isinstance(raw.get("projects"), dict):
        raw = raw["projects"]
    out: dict = {}
    for root_id, value in (raw or {}).items():
        if not isinstance(value, dict):
            continue
        children = [str(c) for c in (value.get("children") or []) if c]
        parent = str(value.get("parent") or "") or None
        out[str(root_id)] = {"parent": parent, "children": children}
    return out


# --------------------------------------------- «вернули в работу» (W31-A1)
def _state_base(cfg) -> Path:
    return Path(getattr(cfg, "state_dir", Path(getattr(cfg, "data_dir", ".")) / "state"))


def work_marks(cfg, room_id) -> dict:
    """``{root_id: {at, note}}`` — задачи, которые человек вернул в работу.

    Только чтение. Пишет их действие `move` (``mark_working``), снимает
    ``clear_working`` при повторном принятии. Ошибки чтения — «меток нет».
    """
    room_id = str(room_id or "")
    if not room_id:
        return {}
    data, _info = _sf.read_json_doc(_state_base(cfg) / room_id / WORK_FILE, None)
    raw = data if isinstance(data, dict) else {}
    return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}


def mark_working(cfg, room_id, root_id, note: str = "") -> dict:
    """Отметить «возвращена в работу»: колонка `working`, пока доска не догнала."""
    room_id, root_id = str(room_id or ""), str(root_id or "")
    if not room_id or not root_id:
        raise ValueError("Не передана комната или задача")
    marks = work_marks(cfg, room_id)
    marks[root_id] = {"at": int(time.time()), "note": " ".join(str(note or "").split())[:400]}
    _sf.write_json_atomic(_state_base(cfg) / room_id / WORK_FILE, marks)
    return marks[root_id]


def clear_working(cfg, room_id, root_id) -> bool:
    """Снять метку «возвращена в работу» (задачу приняли снова)."""
    room_id, root_id = str(room_id or ""), str(root_id or "")
    marks = work_marks(cfg, room_id)
    if root_id not in marks:
        return False
    marks.pop(root_id, None)
    _sf.write_json_atomic(_state_base(cfg) / room_id / WORK_FILE, marks)
    return True


# --------------------------------------- «отправлена на проверку вручную» (W38 K1)
def review_marks(cfg, room_id) -> dict:
    """``{root_id: {at, note}}`` — задачи, которые владелец сам перевёл в «На проверке»."""
    room_id = str(room_id or "")
    if not room_id:
        return {}
    data, _info = _sf.read_json_doc(_state_base(cfg) / room_id / REVIEW_FILE, None)
    raw = data if isinstance(data, dict) else {}
    return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}


def mark_review(cfg, room_id, root_id, note: str = "") -> dict:
    """Поставить метку ручного «На проверке» (working → review)."""
    room_id, root_id = str(room_id or ""), str(root_id or "")
    if not room_id or not root_id:
        raise ValueError("Не передана комната или задача")
    marks = review_marks(cfg, room_id)
    marks[root_id] = {"at": int(time.time()), "note": " ".join(str(note or "").split())[:400]}
    _sf.write_json_atomic(_state_base(cfg) / room_id / REVIEW_FILE, marks)
    return marks[root_id]


def clear_review(cfg, room_id, root_id) -> bool:
    """Снять метку ручного «На проверке» (вернули в работу или приняли)."""
    room_id, root_id = str(room_id or ""), str(root_id or "")
    marks = review_marks(cfg, room_id)
    if root_id not in marks:
        return False
    marks.pop(root_id, None)
    _sf.write_json_atomic(_state_base(cfg) / room_id / REVIEW_FILE, marks)
    return True


def _one(value, limit: int = SUMMARY_SHORT_MAX) -> str:
    text = " ".join(str(value or "").split())
    if limit and len(text) > limit:
        return text[: max(0, limit - 1)].rstrip() + "…"
    return text


def summary_short(summary: dict, rec: dict) -> str:
    """Короткая строка для карточки: чем закончилось / на чём стоит."""
    summary = summary if isinstance(summary, dict) else {}
    rec = rec if isinstance(rec, dict) else {}
    for value in (summary.get("status_reason"), summary.get("preview"),
                  rec.get("summary"), rec.get("text")):
        text = _one(value)
        if text:
            return text
    return ""


def root_done_of(status, detail=None) -> bool:
    """Корневая карточка действительно завершена (K1): статус задачи `done`."""
    return str(status or "") == "done"


def row(rec: dict, summary: dict, *, status: str = "", accepted: bool = False,
        archived: bool = False, waiting=None, parent_id=None, children=None,
        updated_at=None, work_mark=None, review_mark=None, column=None,
        stage_reason=None, kind: str = "root", children_done: int = 0,
        children_blocked: int = 0, lead_summary: str = "", waiting_total=None) -> dict:
    """Одна строка доски для карточки задачи (контракт W31 + W38 K1/K2)."""
    rec = rec if isinstance(rec, dict) else {}
    summary = summary if isinstance(summary, dict) else {}
    items = [item for item in (waiting or []) if isinstance(item, dict)]
    blocking = sum(1 for item in items if item.get("blocking"))
    # W30-QA1: принятая задача — полная заморозка, вопросов у неё больше нет.
    if accepted:
        items, blocking = [], 0
    root_id = str(rec.get("root_id") or summary.get("id") or "")
    progress = summary.get("progress") if isinstance(summary.get("progress"), dict) else {}
    status = str(status or summary.get("status") or "")
    kids = [str(c) for c in (children or []) if c]
    if updated_at is None:
        updated_at = (summary.get("finished_at") or summary.get("started_at")
                      or rec.get("created_at") or 0)
    if column is None:
        column = stage_of(status, accepted=accepted, archived=archived, blocking=blocking)
        if review_mark and not accepted and not archived:
            column = "review"
        if work_mark and not accepted and not archived and column in ("new", "review"):
            column = "working"
    if stage_reason is None:
        stage_reason = str(summary.get("stage_reason") or "")
        if not stage_reason:
            stage_reason = ("принято вами" if accepted and column == "done" else
                            "в архиве" if column == ARCHIVED else
                            "работа идёт" if column == "working" else
                            "ждёт разбора" if column == "new" else "")
    waiting_count = len(items)
    if waiting_total is not None:
        # W38 крит-фикс: «Ждёт вас: N» на доске = серверному needs_you_count.total
        # страницы задачи (включая шаги/блокировки подзадач), иначе бейдж доски
        # и бейдж задачи показывали разные числа.
        waiting_count = max(waiting_count, int(waiting_total or 0))
    return {
        "id": root_id,
        "title": _one(summary.get("title") or rec.get("title") or rec.get("text"), 200),
        "column": column,
        # `stage` — то же значение для старых клиентов и тестов волны 30.
        "stage": column,
        "status": status,
        "assignee": summary.get("assignee") or rec.get("assignee"),
        "steps_done": int(progress.get("done") or 0),
        "steps_total": int(progress.get("total") or 0),
        # Метка «Ждёт вас · N вопросов» — на карточке В РАБОТЕ.
        "waiting_you": bool(waiting_count) and column == "working",
        "waiting_count": waiting_count,
        "waiting_blocking": blocking,
        "needs_you": {"count": waiting_count, "blocking": blocking},
        "accepted": bool(accepted),
        "parent_id": parent_id or None,
        "children_count": len(kids),
        "children_done": int(children_done or 0),
        "children_blocked": int(children_blocked or 0),
        "kind": str(kind or "root"),
        "stage_reason": stage_reason,
        "lead_summary": str(lead_summary or ""),
        "updated_at": int(updated_at or 0),
        "summary_short": summary_short(summary, rec),
    }


def build_rows(records, *, states=None, accepted=None, waiting=None, links_map=None,
               summary_of=None, work_marks_map=None, lifecycle_map=None,
               review_marks_map=None, kinds=None, children_map=None) -> list:
    """Строки доски по записям реестра комнаты (W31 + W38 K1/K2).

    ``lifecycle_map`` — ``{root_id: {column, stage_reason, subtasks_summary}}``:
    колонка и причина считаются один раз в ``routes_tasks`` (K1), а не догадкой.
    ``kinds`` — ``{root_id: "root"|"subtask"}``; ``children_map`` — счётчики детей.
    """
    states = states if isinstance(states, dict) else {}
    accepted = {str(i) for i in (accepted or set())}
    waiting = waiting if isinstance(waiting, dict) else {}
    links_map = links_map if isinstance(links_map, dict) else {}
    work_marks_map = work_marks_map if isinstance(work_marks_map, dict) else {}
    lifecycle_map = lifecycle_map if isinstance(lifecycle_map, dict) else {}
    review_marks_map = review_marks_map if isinstance(review_marks_map, dict) else {}
    kinds = kinds if isinstance(kinds, dict) else {}
    children_map = children_map if isinstance(children_map, dict) else {}
    rows: list = []
    for rec in records or []:
        if not isinstance(rec, dict) or not rec.get("root_id"):
            continue
        root_id = str(rec["root_id"])
        state = states.get(root_id) if isinstance(states.get(root_id), dict) else {}
        summary: dict = {}
        if callable(summary_of):
            try:
                summary = summary_of(rec) or {}
            except Exception:  # noqa: BLE001 - одна карточка не валит доску
                summary = {}
        if not isinstance(summary, dict):
            summary = {}
        # Стадию задачи даёт СТАТУС ЗАПРОСА (он вычисляется из дерева: идущая
        # работа, критик, свод), а статус корневой карточки — запасной путь.
        status = str(summary.get("status") or state.get("status") or "")
        archived = (bool(summary.get("archived")) or status == "archived"
                    or str(state.get("status") or "") == "archived")
        link = links_map.get(root_id) if isinstance(links_map.get(root_id), dict) else {}
        lc = lifecycle_map.get(root_id) if isinstance(lifecycle_map.get(root_id), dict) else {}
        kids = children_map.get(root_id) if isinstance(children_map.get(root_id), dict) else {}
        rows.append(row(rec, summary, status=status, accepted=root_id in accepted,
                        archived=archived,
                        waiting=waiting.get(root_id) or [],
                        parent_id=link.get("parent"), children=link.get("children"),
                        work_mark=work_marks_map.get(root_id),
                        review_mark=review_marks_map.get(root_id),
                        column=lc.get("column"),
                        stage_reason=lc.get("stage_reason"),
                        kind=str(kinds.get(root_id) or rec.get("kind") or "root"),
                        children_done=int(kids.get("done") or 0),
                        children_blocked=int(kids.get("blocked") or 0),
                        lead_summary=str(lc.get("lead_summary") or ""),
                        waiting_total=lc.get("waiting_total")))
        if lc.get("children_count") is not None:
            rows[-1]["children_count"] = int(lc.get("children_count") or 0)
    rows.sort(key=lambda item: (-int(item.get("updated_at") or 0),
                                ARCHIVED == item.get("column"), str(item.get("id") or "")))
    return rows


def counts(rows) -> dict:
    """Счётчики по колонкам + архив. Число в колонке = числу карточек в ней."""
    out = {stage: 0 for stage in COLUMNS}
    out[ARCHIVED] = 0
    out["total"] = 0
    for item in rows or []:
        column = str((item or {}).get("column") or "")
        if column in out:
            out[column] += 1
        out["total"] += 1          # всего задач, включая неизвестную колонку
    return out


def payload(room_id: str, rows, *, now=None) -> dict:
    """Тело ответа ``GET /api/rooms/{room}/tasks`` (контракт W31)."""
    return {"tasks": list(rows or []), "columns": list(COLUMNS),
            "counts": counts(rows), "room": str(room_id or ""),
            "labels": dict(STAGE_RU), "hints": dict(STAGE_HINTS),
            "at": int(now or time.time())}


def allowed_moves(column: str) -> list:
    """Допустимые ``to`` для действия `move` из этой колонки (контракт W31)."""
    return list(MOVES.get(str(column or ""), ()))


def _children_counts(children) -> dict:
    """Счётчики подзадач по статусам (K2): ``{total, done, working, blocked, new}``."""
    out = {"total": 0, "done": 0, "working": 0, "blocked": 0, "new": 0}
    for item in children or []:
        if isinstance(item, dict):
            status = str(item.get("status") or "")
        else:
            status = str(item or "")
        out["total"] += 1
        if status in ("done", "archived"):
            out["done"] += 1
        elif status == "blocked":
            out["blocked"] += 1
        elif status in _NEW_STATUSES or status == "":
            out["new"] += 1
        else:
            out["working"] += 1
    return out


def _spec_approved(cfg, room, root_id: str, detail=None) -> bool:
    """Согласовано ли ТЗ (K1): detail.spec.state или файл ТЗ без записи модели."""
    if isinstance(detail, dict):
        spec = detail.get("spec")
        if isinstance(spec, dict) and spec.get("state"):
            return str(spec.get("state")) == "approved"
    if cfg is None or not root_id:
        return False
    try:
        try:
            from . import task_spec as spec_mod
        except ImportError:  # pragma: no cover
            import task_spec as spec_mod  # type: ignore
        store = spec_mod.load(cfg, root_id) or {}
        if not store:
            return False
        approved = int(store.get("approved_at") or 0)
        reopened = int(store.get("reopened_at") or 0)
        return bool(approved and reopened <= approved)
    except Exception:  # noqa: BLE001 - согласование вторично
        return False


def _open_counts(detail, waiting) -> dict:
    """Открытые пункты задачи: вопросы, решения, шаги, согласования, лимиты, действия."""
    out = {"questions": 0, "decisions": 0, "steps": 0, "approvals": 0, "limits": 0,
           "actions": 0}
    if isinstance(detail, dict):
        for q in detail.get("open_questions") or []:
            if not isinstance(q, dict):
                continue
            if q.get("answered") or q.get("dismissed") or q.get("auto_closed"):
                continue
            if str(q.get("state") or "") in ("answered", "dismissed", "closed"):
                continue
            out["questions"] += 1
        for d in detail.get("decisions") or []:
            if not isinstance(d, dict):
                continue
            if d.get("open") is False or d.get("needs_you") is False:
                continue
            status = str(d.get("status") or "")
            if status in ("accepted", "rejected", "dismissed", "superseded", "closed"):
                continue
            out["decisions"] += 1
        for s in detail.get("next_steps") or []:
            if not isinstance(s, dict):
                continue
            if s.get("done") or s.get("cancelled_by_answer"):
                continue
            if str(s.get("state") or "") in ("done", "cancelled", "dismissed"):
                continue
            out["steps"] += 1
        for a in detail.get("approvals") or []:
            if isinstance(a, dict) and a.get("needs_you"):
                out["approvals"] += 1
        limit_ids = {str(x.get("card_id") or x.get("id") or "") for x in (detail.get("limits") or [])
                     if isinstance(x, dict)}
        blocked_ids: set = set()
        for node in detail.get("tree") or []:
            if not isinstance(node, dict):
                continue
            if str(node.get("status") or "") != "blocked":
                continue
            if isinstance(node.get("hold"), dict):
                continue
            nid = str(node.get("id") or "")
            if nid and nid in limit_ids:
                continue
            if nid:
                blocked_ids.add(nid)
        for sub in detail.get("subtasks") or []:
            if not isinstance(sub, dict) or not isinstance(sub.get("blocked"), dict):
                continue
            sid = str(sub.get("id") or "")
            if sid and sid not in limit_ids:
                blocked_ids.add(sid)
        out["actions"] = len(blocked_ids)
        out["limits"] = len([x for x in (detail.get("limits") or []) if isinstance(x, dict)])
        return out
    for item in waiting or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "")
        if kind == "question":
            out["questions"] += 1
        elif kind == "decision":
            out["decisions"] += 1
        elif kind == "approval":
            out["approvals"] += 1
        elif kind == "step":
            out["steps"] += 1
        elif kind == "limit":
            out["limits"] += 1
        elif kind in ("action", "blocked"):
            out["actions"] += 1
    return out


def lifecycle(cfg, room, root_id, *, status: str = "", accepted: bool = False,
              archived: bool = False, detail=None, children=None, waiting=None,
              work_mark=False, review_mark=False, subtasks=None, open_counts=None,
              kind: str = "root") -> dict:
    """Колонка и причина текущего состояния задачи (K1 / Д114, Д106).

    Возвращает ``{column, stage, stage_reason, conditions}``. ``column``:

    * ``archived`` — архив (полная заморозка);
    * ``done`` — принято человеком (полная заморозка);
    * ``review`` — ТОЛЬКО если корневая карточка ``done``, ТЗ согласовано, нет
      открытых вопросов/решений/шагов/согласований, нет подзадач не-done и нет
      ожидания человека, ИЛИ владелец перевёл вручную (``review_mark``);
    * ``working`` — всё остальное незавершённое (миграция вычислением);
    * ``new`` — ещё не начатая задача без подзадач и движения.
    """
    detail = detail if isinstance(detail, dict) else None
    status = str(status or (detail or {}).get("status") or "")
    accepted = bool(accepted or (detail or {}).get("accepted"))
    archived = bool(archived or (detail or {}).get("archived") or status == "archived")
    if archived:
        return {"column": ARCHIVED, "stage": ARCHIVED, "stage_reason": "в архиве",
                "conditions": {"archived": True}}
    if accepted:
        return {"column": "done", "stage": "done", "stage_reason": "принято вами",
                "conditions": {"accepted": True}}
    if review_mark:
        return {"column": "review", "stage": "review",
                "stage_reason": "отправлено на проверку вручную",
                "conditions": {"manual_review": True}}
    kids = children
    if kids is None and isinstance(detail, dict):
        kids = detail.get("subtasks")
    if kids is None:
        kids = subtasks
    kid_counts = _children_counts(kids)
    tree_pending = 0
    if isinstance(detail, dict) and isinstance(detail.get("tree"), list):
        for node in detail.get("tree") or []:
            if not isinstance(node, dict):
                continue
            if str(node.get("id") or "") == str(root_id or ""):
                continue
            if str(node.get("status") or "") not in ("done", "archived"):
                tree_pending += 1
    if detail is not None or waiting is not None:
        counts = _open_counts(detail, waiting)
    else:
        counts = {"questions": 0, "decisions": 0, "steps": 0, "approvals": 0, "limits": 0,
                  "actions": 0}
    if isinstance(open_counts, dict):
        for key in ("questions", "decisions", "steps", "approvals", "limits", "actions"):
            if key in open_counts:
                counts[key] = max(int(counts.get(key) or 0), int(open_counts.get(key) or 0))
    open_counts = counts
    waiting_total = sum(open_counts.values())
    root_done = status == "done" or (isinstance(detail, dict)
                                     and str((detail.get("tree") or [{}])[0].get("status")
                                             if detail.get("tree") else "") == "done"
                                     and detail.get("status") == "done")
    spec_ok = _spec_approved(cfg, room, root_id, detail)
    conditions = {"root_done": bool(root_done), "spec_approved": bool(spec_ok),
                  "open": dict(open_counts), "waiting": waiting_total,
                  "children": dict(kid_counts), "tree_pending": tree_pending}
    force_working = bool(work_mark)
    if str(kind or "root") == "subtask":
        # K2/критик-фикс: подзадача — самостоятельная задача комнаты; условие
        # «ТЗ согласовано» относится к корню проекта, а не к каждой подзадаче.
        # done подзадачи = работа сдана (ждёт проверки), blocked — ждёт человека.
        if not status or status in _NEW_STATUSES:
            return {"column": "new", "stage": "new", "stage_reason": "ждёт разбора",
                    "conditions": conditions}
        if status in ("done", "done_system", "accepted"):
            return {"column": "done", "stage": "done", "stage_reason": "",
                    "conditions": conditions}
        if status in ("review", "reviewing", "synthesizing"):
            return {"column": "review", "stage": "review",
                    "stage_reason": "на проверке",
                    "conditions": conditions}
        if waiting_total > 0:
            reason = "ждёт вашего ответа: %d" % waiting_total
        elif status == "blocked":
            reason = "ждёт вашего ответа: 1"
        else:
            reason = "работа идёт"
        return {"column": "working", "stage": "working", "stage_reason": reason,
                "conditions": conditions}
    if not root_done:
        started = bool(kid_counts["total"] or waiting_total or not status
                       or status not in _NEW_STATUSES)
        if not started:
            return {"column": "new", "stage": "new", "stage_reason": "ждёт разбора",
                    "conditions": conditions}
        if waiting_total:
            reason = "ждёт вашего ответа: %d" % waiting_total
        elif kid_counts["total"] and kid_counts["done"] < kid_counts["total"]:
            reason = "в работе %d из %d подзадач" % (kid_counts["done"], kid_counts["total"])
        elif not spec_ok and (kid_counts["total"] or status in ("running", "review", "reviewing",
                                                               "synthesizing", "failed",
                                                               "needs_you", "blocked")):
            reason = "ТЗ не согласовано"
        else:
            reason = "работа идёт"
        return {"column": "working", "stage": "working", "stage_reason": reason,
                "conditions": conditions}
    # Корневая карточка done: «На проверке» — только при полном выполнении (K1).
    blockers = waiting_total
    kids_pending = kid_counts["total"] - kid_counts["done"]
    ready_for_review = (spec_ok and blockers == 0 and kids_pending <= 0
                        and tree_pending <= 0 and not force_working)
    if ready_for_review:
        return {"column": "review", "stage": "review",
                "stage_reason": "работа закончена — можно принять",
                "conditions": conditions}
    if waiting_total:
        reason = "ждёт вашего ответа: %d" % waiting_total
    elif not spec_ok:
        reason = "ТЗ не согласовано"
    elif kids_pending > 0:
        reason = "в работе %d из %d подзадач" % (kid_counts["done"], kid_counts["total"])
    elif tree_pending > 0:
        reason = "в работе: незавершённых карточек — %d" % tree_pending
    else:
        reason = "работа идёт"
    return {"column": "working", "stage": "working", "stage_reason": reason,
            "conditions": conditions}


def column_for(cfg, room, root_id, *, status="", accepted=None, archived: bool = False,
               blocking: int = 0, detail=None, work_mark=None, review_mark=None) -> str:
    """Колонка ОДНОЙ задачи — для ``board_column`` в ответе страницы задачи (K1)."""
    root_id = str(root_id or "")
    room_id = str((room or {}).get("id") or "") if isinstance(room, dict) else str(room or "")
    if accepted is None:
        try:
            try:
                from . import passports as _passports
            except ImportError:  # pragma: no cover
                import passports as _passports       # type: ignore
            accepted = bool(_passports.is_accepted(cfg, room, root_id))
        except Exception:  # noqa: BLE001 - отметка вторична
            accepted = False
    if work_mark is None:
        try:
            work_mark = root_id in work_marks(cfg, room_id)
        except Exception:  # noqa: BLE001
            work_mark = False
    if review_mark is None:
        try:
            review_mark = root_id in review_marks(cfg, room_id)
        except Exception:  # noqa: BLE001
            review_mark = False
    waiting = None
    if blocking:
        waiting = [{"kind": "question"}] * max(0, int(blocking))
    # W38 K1: колонка зависит от открытых пунктов и подзадач. Если вызывающий не
    # передал деталь (действие move/accept), читаем её и граф проекта здесь.
    if detail is None and cfg is not None and root_id and room_id:
        try:
            try:
                from . import engine_read as _reader
            except ImportError:  # pragma: no cover
                import engine_read as _reader  # type: ignore
            board = str((room or {}).get("board") or getattr(cfg, "board", "") or "team") \
                if isinstance(room, dict) else "team"
            detail = _reader.request_detail(cfg, board, root_id, room) or {}
        except Exception:  # noqa: BLE001 - деталь вторична
            detail = None
    if isinstance(detail, dict) and not detail.get("subtasks") and cfg is not None and room:
        try:
            try:
                from . import projects as _projects
            except ImportError:  # pragma: no cover
                import projects as _projects  # type: ignore
            detail = dict(detail)
            detail["subtasks"] = _projects.subtasks_for(cfg, room, root_id)
        except Exception:  # noqa: BLE001 - подзадачи вторичны
            pass
    result = lifecycle(cfg, room, root_id, status=status, accepted=bool(accepted),
                       archived=archived, detail=detail, waiting=waiting,
                       work_mark=bool(work_mark), review_mark=bool(review_mark),
                       kind=str((detail or {}).get("kind") or "root")
                       if isinstance(detail, dict) else "root")
    return str(result.get("column") or "working")


__all__ = ["COLUMNS", "STAGES", "ARCHIVED", "STAGE_RU", "STAGE_HINTS", "STATUS_COLUMN",
           "STATUS_STAGE", "PROJECTS_FILE", "WORK_FILE", "REVIEW_FILE", "MOVES", "stage_of",
           "links", "work_marks", "mark_working", "clear_working", "review_marks",
           "mark_review", "clear_review", "summary_short", "row", "build_rows", "counts",
           "payload", "allowed_moves", "column_for", "lifecycle", "root_done_of"]
