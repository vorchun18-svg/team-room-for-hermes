"""«Замри» и автозапуски комнаты (волна 38, K6 / Д105, Д118).

Политика — одно место, через которое проходят ВСЕ автоматические карточки:
обновление свода (`svod_live`), раунд критика (`critic_loop`), итоговая сверка
(`final_check`), уточнение (`thread.post_message`) и сводный итог (`summary`).

Правила (контракт K6)
---------------------
* В колонках «На проверке», «Готово», «В архиве» комната замирает: ни одной
  автокарточки (``frozen_review`` / ``frozen_done`` / ``frozen_archived``).
* У задачи, которая ждёт ответа человека и в которой с прошлого автозапуска
  не появилось нового материала (отпечаток ``hash`` не менялся), автозапуск
  не идёт (``waiting_answer_no_new_material`` / ``no_new_material``).
* Не чаще чем раз в N минут на задачу (``min_gap``).
* Не более M служебных карточек на одну реплику человека (``reply_limit``).

Состояние — ``data/state/<room>/autorun.json`` (только данные комнаты, в доску
ничего не пишется). Модуль не вызывает моделей и не создаёт карточек сам:
решение принимает вызывающий код, а ``record`` запоминает факт запуска.

Правило про внешние действия (K5в) живёт здесь же одной строкой, чтобы его
проверяли тесты формулировок: push, установка и удаление — только по видимому
«да» владельца.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

try:  # пакетный и «плоский» импорт
    from . import statefiles as sf
except ImportError:  # pragma: no cover
    import statefiles as sf  # type: ignore

#: Виды автозапусков (контракт K6; 1.16.0 — надзор руководителя).
KINDS = ("svod_update", "critic_round", "final_check", "clarification", "summary",
         "supervision", "leader_decision")
KIND_RU = {
    "svod_update": "Обновление свода (авто)",
    "critic_round": "Раунд критика",
    "final_check": "Итоговая сверка с ТЗ",
    "clarification": "Уточнение руководителю",
    "summary": "Сводный итог",
    "supervision": "Карточка руководителю «Разобрать остановку»",
    "leader_decision": "Карточка руководителю «Решить за владельца»",
}

#: «Не чаще раза в N минут на задачу» (по умолчанию; комната может поменять
#: `autorun_min_gap_s.<kind>` в своих настройках).
MIN_GAP_S = {
    "svod_update": 1800,       # свод — не чаще раза в 30 минут
    "critic_round": 0,         # цикл сам ждёт карточку; ограничивает лимит на реплику
    "final_check": 1800,       # итоговая сверка — не чаще раза в 30 минут
    "clarification": 0,        # уточнение — без паузы; открытая карточка пакетирует сообщения
    "summary": 1800,
    "supervision": 7200,       # надзор: не чаще 1 карточки на причину/корень в 2 часа
    "leader_decision": 600,   # «Решить за владельца»: не чаще раза в 10 минут на задачу
}
#: «Не более M служебных карточек на одну реплику» (по умолчанию).
MAX_PER_REPLY = 3

FROZEN_COLUMNS = ("review", "done", "archived")
STATE_FILE = "autorun.json"

#: K5(в): внешние действия — только с видимым «да» владельца.
EXTERNAL_ACTION_RULE = (
    "Внешние действия — push в удалённый репозиторий, установка программ и "
    "удаление файлов — выполняются только после видимого «да» владельца "
    "(кнопка или явный ответ в задаче). Без «да» агент готовит и предлагает, "
    "но не делает."
)

#: Правило для экрана «Диагностика» и docs/AUTORUN.md (read-only).
RULES = [
    {"kind": "svod_update", "title": "Обновление свода (авто)", "min_gap_s": 1800,
     "when": "только при новом материале после прошлой версии; не в «На проверке»/«Готово»/«Архив»"},
    {"kind": "critic_round", "title": "Раунд критика", "min_gap_s": 0,
     "when": "после готового свода; не в замороженных колонках; не более 3 служебных карточек на реплику"},
    {"kind": "final_check", "title": "Итоговая сверка с ТЗ", "min_gap_s": 1800,
     "when": "после изменения ТЗ или свода; не в замороженных колонках"},
    {"kind": "clarification", "title": "Уточнение руководителю", "min_gap_s": 0,
     "when": "на новое сообщение человека; открытая карточка пакетирует; не в замороженных колонках"},
    {"kind": "summary", "title": "Сводный итог", "min_gap_s": 1800,
     "when": "не в «На проверке»/«Готово»/«Архив» и при новом материале"},
    {"kind": "supervision", "title": "Карточка руководителю «Разобрать остановку»", "min_gap_s": 7200,
     "when": "только когда самолечение не помогло или причина не из безопасного списка; "
             "не чаще 1 карточки на причину/корень в 2 часа, не больше 3 попыток; "
             "не в «На проверке»/«Готово»/«Архив»"},
    {"kind": "leader_decision", "title": "Карточка руководителю «Решить за владельца»", "min_gap_s": 600,
     "when": "пункты уровня ≤ шкалы доверия, для которых правила не дают однозначного ответа; "
             "одна карточка на задачу на набор пунктов; не чаще раза в 10 минут; "
             "не в «На проверке»/«Готово»/«Архив»"},
]


def _room_id(room) -> str:
    return str((room or {}).get("id") or "") if isinstance(room, dict) else str(room or "")


def _board(room) -> str:
    return str((room or {}).get("board") or "") if isinstance(room, dict) else ""


def _has_state(cfg) -> bool:
    """Есть ли у конфига хранилище комнаты (в юнит-тестах бывает SimpleNamespace)."""
    return cfg is not None and (hasattr(cfg, "state_dir") or hasattr(cfg, "data_dir"))


def state_path(cfg, room) -> Path:
    base = getattr(cfg, "state_dir", None)
    if base is None:
        data_dir = getattr(cfg, "data_dir", None)
        if data_dir is not None:
            base = Path(data_dir) / "state"
        else:
            base = Path(getattr(cfg, "tmp_dir", None) or Path(".")) / "state"
    return Path(base) / _room_id(room) / STATE_FILE


def load_state(cfg, room) -> dict:
    room_id = _room_id(room)
    if not room_id:
        return {"room": "", "roots": {}}
    data = sf.read_json(state_path(cfg, room), {})
    if not isinstance(data, dict):
        data = {}
    roots = data.get("roots") if isinstance(data.get("roots"), dict) else {}
    out = {"room": room_id, "roots": {}}
    for rid, value in roots.items():
        if isinstance(value, dict):
            out["roots"][str(rid)] = value
    out["updated_at"] = int(data.get("updated_at") or 0)
    return out


def save_state(cfg, room, state: dict) -> None:
    room_id = _room_id(room)
    if not room_id:
        return
    state = state if isinstance(state, dict) else {}
    state["room"] = room_id
    state["updated_at"] = int(time.time())
    path = state_path(cfg, room)
    with sf.lock_for(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        sf.write_json_atomic(path, state)


def _text(value, limit: int = 200) -> str:
    return " ".join(str(value or "").split())[:limit]


#: Служебные метки ленты (1.18.0, A4): собственные карточки/комментарии автоматики —
#: НЕ событие для свода, сверки и отпечатка материала.
SERVICE_MARKS = ("[критик", "[надзор", "[итоговая сверка", "[обновление свода",
                 "[контроль моделей", "[лимит стоимости", "[михаил · учтено",
                 "[руководитель ·", "[автосвод", "final_check", "автосвод")


def _is_service_thread_item(item) -> bool:
    """Служебный комментарий/карточка автоматики — не реальное событие."""
    if not isinstance(item, dict):
        return False
    text = str(item.get("text") or "").lower()
    if any(mark in text for mark in SERVICE_MARKS):
        return True
    # системные события timeline (не сообщения человека/результаты работы)
    if str(item.get("kind") or "") in ("supervision", "leader_auto", "model_guard",
                                       "final_check", "svod"):
        return True
    return False


def _detail_hash(detail) -> str:
    """Отпечаток «материала» задачи: свод, ТЗ, лента, открытые пункты.

    Если он не менялся — нового материала нет. Считаем только устойчивые поля
    (без времени и статусов-часов), чтобы один и тот же материал давал один хэш.
    """
    detail = detail if isinstance(detail, dict) else {}
    syn = detail.get("synthesis") if isinstance(detail.get("synthesis"), dict) else {}
    spec = detail.get("spec") if isinstance(detail.get("spec"), dict) else {}
    thread = detail.get("thread") if isinstance(detail.get("thread"), list) else []
    last_msgs = []
    for item in thread[-12:]:
        if not isinstance(item, dict):
            continue
        if _is_service_thread_item(item):
            continue                      # 1.18.0 (A4): служебная лента — не материал
        last_msgs.append([str(item.get("kind") or ""), str(item.get("id") or ""),
                          int(item.get("at") or 0), _text(item.get("text"), 120)])
    payload = {
        "version": int(syn.get("version") or 0),
        "at": int(syn.get("at") or 0),
        "text": _text(syn.get("text_md"), 400),
        "spec_version": int(spec.get("version") or 0),
        "spec_state": str(spec.get("state") or ""),
        "spec_approved_at": int(spec.get("approved_at") or 0),
        "thread_count": len(thread),
        "thread_tail": last_msgs,
        "questions": len(detail.get("open_questions") or []),
        "decisions": len(detail.get("decisions") or []),
        "steps": len(detail.get("next_steps") or []),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _reply_key(detail) -> str:
    """Ключ последней реплики человека в ленте (для лимита карточек на реплику)."""
    detail = detail if isinstance(detail, dict) else {}
    thread = detail.get("thread") if isinstance(detail.get("thread"), list) else []
    for item in reversed(thread):
        if not isinstance(item, dict):
            continue
        author = str(item.get("author_kind") or item.get("author") or "")
        if author not in ("mikhail", "Михаил", "human"):
            continue
        return "m:%s:%s" % (str(item.get("id") or ""), int(item.get("at") or 0))
    return ""


def _waiting_answer(detail) -> bool:
    """Есть ли открытый вопрос человеку (задача ждёт ответа)."""
    detail = detail if isinstance(detail, dict) else {}
    for q in detail.get("open_questions") or []:
        if not isinstance(q, dict):
            continue
        if q.get("answered") or q.get("dismissed") or q.get("auto_closed"):
            continue
        if str(q.get("for") or "mikhail") == "mikhail":
            return True
    return False


def _min_gap(room, kind: str) -> int:
    default = int(MIN_GAP_S.get(kind, 1800))
    if isinstance(room, dict):
        raw = room.get("autorun_min_gap_s")
        if isinstance(raw, dict) and raw.get(kind) is not None:
            try:
                return max(0, min(86400, int(raw.get(kind))))
            except (TypeError, ValueError):
                pass
    return default


def _max_per_reply(room) -> int:
    if isinstance(room, dict) and room.get("autorun_max_per_reply") is not None:
        try:
            return max(1, min(10, int(room.get("autorun_max_per_reply"))))
        except (TypeError, ValueError):
            pass
    return MAX_PER_REPLY


def _column_of(cfg, room, rid: str, detail, status: str = "") -> str:
    detail = detail if isinstance(detail, dict) else {}
    detail = dict(detail)
    status = str(status or detail.get("status") or "")
    accepted = bool(detail.get("accepted"))
    archived = bool(detail.get("archived"))
    if not detail.get("subtasks") and cfg is not None and room:
        # K1: «На проверке» только когда все подзадачи сделаны; если деталь
        # пришла без подзадач (сторож/уточнение), берём граф проекта.
        try:
            try:
                from . import projects as _projects
            except ImportError:  # pragma: no cover
                import projects as _projects  # type: ignore
            detail["subtasks"] = _projects.subtasks_for(cfg, room, rid)
        except Exception:  # noqa: BLE001 - подзадачи вторичны
            pass
    if not status and not accepted and not archived and cfg is not None:
        try:
            try:
                from . import engine_read as _reader
            except ImportError:  # pragma: no cover
                import engine_read as _reader  # type: ignore
            states = _reader.request_states(cfg, _board(room), [rid]) or {}
            status = str(((states.get(rid) or {}).get("status")) or "")
        except Exception:  # noqa: BLE001 - статус вторичен
            status = ""
    try:
        try:
            from . import tasks_board as _board_mod
        except ImportError:  # pragma: no cover
            import tasks_board as _board_mod  # type: ignore
        return str(_board_mod.column_for(cfg, room, rid, status=status, accepted=accepted,
                                          archived=archived, detail=detail) or "")
    except Exception:  # noqa: BLE001 - если колонку не узнать, считаем «рабочей»
        return "working"


def may_autorun(cfg, room, rid, kind: str, *, detail=None, now=None, status: str = ""):
    """Можно ли сейчас автоматически создать служебную карточку.

    Возвращает ``(bool, reason)``. ``reason`` — машинный код: ``ok``,
    ``unknown_kind``, ``frozen_review``, ``frozen_done``, ``frozen_archived``,
    ``waiting_answer_no_new_material``, ``no_new_material``, ``min_gap``,
    ``reply_limit``.
    """
    kind = str(kind or "").strip()
    if kind not in KINDS:
        return False, "unknown_kind"
    rid = str(rid or "")
    if not rid:
        return False, "no_task"
    # 1.18.0 (B): корень на паузе — ни одной автокарточки и никаких автозапусков.
    try:
        try:
            from . import root_control as _root_ctl
        except ImportError:  # pragma: no cover
            import root_control as _root_ctl  # type: ignore
        if _root_ctl.is_paused(cfg, room, rid):
            return False, "paused"
    except Exception:  # noqa: BLE001 - проверка паузы вторична
        pass
    detail = detail if isinstance(detail, dict) else {}
    now = int(time.time() if now is None else now)
    column = _column_of(cfg, room, rid, detail, status=status)
    if column in FROZEN_COLUMNS:
        return False, "frozen_%s" % column
    if not _has_state(cfg):
        # Без хранилища (юнит-тесты на словарях) проверяем только «замри»:
        # лимиты частоты и отпечаток материала живут в файле состояния комнаты.
        return True, "ok"
    state = load_state(cfg, room)
    node = state["roots"].get(rid) if isinstance(state["roots"].get(rid), dict) else {}
    last = node.get("last") if isinstance(node.get("last"), dict) else {}
    entry = last.get(kind) if isinstance(last.get(kind), dict) else {}
    digest = _detail_hash(detail)
    waiting = _waiting_answer(detail)
    # 1.16.0: надзор — это не «новый материал», а реакция на остановку: для него
    # действуют только «замри», интервал на карточку и лимит на реплику.
    if kind != "supervision":
        if waiting and entry and str(entry.get("hash") or "") == digest:
            return False, "waiting_answer_no_new_material"
        if kind in ("svod_update", "final_check", "summary"):
            if entry and str(entry.get("hash") or "") == digest:
                return False, ("no_new_material" if kind != "final_check"
                               else "no_spec_or_svod_change")
    gap = _min_gap(room, kind)
    last_at = int(entry.get("at") or 0)
    if last_at and gap and now - last_at < gap:
        return False, "min_gap"
    # Лимит служебных карточек на одну реплику человека.
    reply = _reply_key(detail)
    replies = node.get("replies") if isinstance(node.get("replies"), dict) else {}
    counts = replies.get(reply) if reply and isinstance(replies.get(reply), dict) else {}
    total = sum(int(v or 0) for v in counts.values())
    if reply and total >= _max_per_reply(room):
        return False, "reply_limit"
    return True, "ok"


def record(cfg, room, rid, kind: str, *, detail=None, now=None) -> dict:
    """Запомнить автозапуск (после фактического создания карточки).

    Идемпотентно по ``(rid, kind, now)`` не требуется: каждая запись — факт
    запуска; повторный вызов в ту же секунду просто обновит время.
    """
    kind = str(kind or "").strip()
    rid = str(rid or "")
    if kind not in KINDS or not rid or cfg is None or not _has_state(cfg):
        return {}
    detail = detail if isinstance(detail, dict) else {}
    now = int(time.time() if now is None else now)
    state = load_state(cfg, room)
    node = state["roots"].setdefault(rid, {})
    if not isinstance(node, dict):
        node = {}
        state["roots"][rid] = node
    last = node.setdefault("last", {})
    if not isinstance(last, dict):
        last = {}
        node["last"] = last
    digest = _detail_hash(detail)
    last[kind] = {"at": now, "hash": digest}
    reply = _reply_key(detail)
    if reply:
        replies = node.setdefault("replies", {})
        if not isinstance(replies, dict):
            replies = {}
            node["replies"] = replies
        counts = replies.setdefault(reply, {})
        if not isinstance(counts, dict):
            counts = {}
            replies[reply] = counts
        counts[kind] = int(counts.get(kind) or 0) + 1
        # Держим только последние 20 реплик — файл не растёт бесконечно.
        if len(replies) > 20:
            ordered = sorted(replies.items(),
                             key=lambda pair: max([int(v or 0) for v in
                                                   (pair[1] or {}).values()] or [0]),
                             reverse=True)[:20]
            node["replies"] = dict(ordered)
    save_state(cfg, room, state)
    return {"root_id": rid, "kind": kind, "at": now, "hash": digest}


def state_view(cfg, room) -> dict:
    """Read-only снимок для экрана «Диагностика» и ``GET /api/autorun``."""
    state = load_state(cfg, room)
    return {
        "room": _room_id(room),
        "rules": [dict(rule) for rule in RULES],
        "external_action_rule": EXTERNAL_ACTION_RULE,
        "roots": state.get("roots") or {},
        "updated_at": int(state.get("updated_at") or 0),
    }


__all__ = ["KINDS", "KIND_RU", "MIN_GAP_S", "MAX_PER_REPLY", "FROZEN_COLUMNS", "STATE_FILE",
           "EXTERNAL_ACTION_RULE", "RULES", "load_state", "save_state", "may_autorun",
           "record", "state_view", "state_path"]
