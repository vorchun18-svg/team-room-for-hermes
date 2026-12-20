# -*- coding: utf-8 -*-
"""Надзор руководителя (1.16.0, волна 39).

Владелец: «Руководитель — надзиратель: пинает сотрудников, следит, чтобы работа
была доделана; следит за ВСЕМИ подчинёнными, включая критика... решает не саму
задачу, а ПРИЧИНУ остановки... Вопросы и действия с карточками решаются внутри
главной задачи... Ничего не должно висеть».

Модуль ДЕТЕРМИНИРОВАННЫЙ (ни одного вызова LLM) и работает в существующем
стороже (`server/watcher.py`, свой цикл раз в минуту). Для каждого корня задачи,
пока он не в «На проверке»/«Готово»/«Архиве» и есть незавершённое:

* обходит ВСЕХ подчинённых корня — исполнителей, критика, итоговую сверку,
  служебные карточки: blocked / crashed / gave_up / rate_limited / timed_out /
  reclaimed-петли, running без heartbeat, ready/todo, которые никто не берёт
  дольше порога, критик/сверка не отработали смену, review-петли, пустое
  «ждёт ответа руководителя» дольше порога;
* ставит диагноз причины (`server/executor_health.py`: нет навыка, лимит
  провайдера, локальная модель недоступна, нет прав, нет канала, воркер умер,
  зависший воркер, неготовый исполнитель, ждёт решения человека);
* лечит безопасными детерминированными действиями: штатный перезапуск (не
  больше 3 попыток), штатный reclaim зависшего воркера, копирование
  недостающего навыка из `hermes-agent/skills/<кат>/<навык>` в
  `profiles/<p>/skills/<кат>/<навык>` (только добавление несуществующего
  каталога, без перезаписи и удаления, с записью как откатить), переназначение
  на готового исполнителя (readiness ok), пауза с таймером возврата для лимита
  провайдера;
* если самолечение не помогло или причина не из безопасного списка — ОДНА
  карточка руководителю комнаты «Разобрать остановку: <кратко>» с диагнозом и
  фактами; не чаще 1 карточки на причину/корень в 2 часа, не больше 3 попыток,
  через политику `autorun_policy` (`kind="supervision"`);
* владельцу служебное не показывается: неактуальные заблокированные карточки
  без решения (заглушки `initial_status`, «архивировать/закрыть/перезапустить»)
  и служебные вопросы закрываются надзором с пометкой «закрыто надзором:
  причина» и кнопкой «Вернуть» (`supervision_restore`);
* для корня в «На проверке/Готово/Архиве» или когда всё выполнено — тик
  ничего не делает («надзор выключен»).

Состояние — `data/state/<room>/supervision.json` (только данные комнаты; в
доску пишет только штатный `engine_write` — те же команды, что у кнопок).
Публично: :func:`tick`, :func:`attach`, :func:`restore`, :func:`settings`,
:func:`is_service_text`, :func:`heal_missing_skill`, :func:`state_view`.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path

try:  # пакетный и «плоский» импорт
    from . import executor_health as health
    from . import statefiles as sf
except ImportError:  # pragma: no cover
    import executor_health as health       # type: ignore
    import statefiles as sf                # type: ignore

#: Свой цикл в стороже: раз в минуту (постановка: 1–2 мин).
TICK_S = 60.0
STATE_FILE = "supervision.json"
#: Колонки, в которых комната замирает: надзор выключен.
FROZEN_COLUMNS = ("review", "done", "archived")
CLOSED_STATUSES = ("done", "archived", "cancelled", "accepted", "done_system")
#: Заголовок карточки руководителю.
CARD_TITLE_PREFIX = "Разобрать остановку: "
#: Метка тела карточки руководителю (по ней узнаём свою).
CARD_MARK = "[Надзор · разобрать остановку]"
#: Пометка закрытого надзором пункта.
CLOSED_LABEL = "закрыто надзором: %s"
#: Действие «Вернуть» у закрытого надзором пункта.
RESTORE_ACTION = {"id": "supervision_restore", "label": "Вернуть", "kind": "restore"}

#: Значения по умолчанию (комната может переопределить в `room["supervision"]`).
DEFAULTS = {
    "enabled": True,
    "self_heal": True,          # настройка комнаты supervision.self_heal (по умолчанию ВКЛ)
    "stale_s": 15 * 60,         # running без heartbeat — зависший воркер
    "take_timeout_s": 10 * 60,  # ready/todo, которые никто не берёт
    "empty_wait_s": 15 * 60,    # пустое «ждёт ответа руководителя»
    "pause_s": 600,             # первая пауза при лимите провайдера
    "pause_max_s": 3600,
    "card_gap_s": 2 * 3600,     # не чаще 1 карточки на причину/корень в 2 часа
    "max_attempts": 3,          # не больше 3 попыток самолечения
    "loss_limit_pct": 20,       # 1.18.0: доля потерь за сутки → надзор поднимает флаг
    "loop_limit": 3,            # 1.18.0: ≥3 возвратов/перезапусков → стоп-кран (block)
}

#: Служебные формулировки, которые владельцу не показываются (решение человека не нужно).
SERVICE_RE = re.compile(
    r"(?i)(initial_status|заглушк|архивир\w*|удалить карточку|удалять карточку|"
    r"закрыть карточку|закрыть задачу|перезапустить карточку|перезапустить задачу|"
    r"служебн\w*)")

_PROFILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@+-]{0,63}$")
_SKILL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@+-]{0,63}$")
_BUNDLED = ("hermes-agent", "skills")
#: Успешные итоги попытки — серия падений начинается заново.
_OK_OUTCOMES = ("completed", "done", "review_requested")
_FAIL_OUTCOMES = ("crashed", "gave_up", "failed", "timed_out", "rate_limited")


class SupervisionError(Exception):
    """Ошибка надзора: ``code`` — как у API (``conflict`` → 409)."""

    def __init__(self, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.code = str(code or "bad_request")
        self.message = str(message)
        self.detail = dict(detail or {})


# --------------------------------------------------------------- настройки ---

def _int(value, default=0):
    try:
        if isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _num(value, default: float = 0.0) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return default


def _room_id(room) -> str:
    if isinstance(room, dict):
        return str(room.get("id") or "")
    return str(room or "")


def _room_board(room, cfg=None) -> str:
    value = str((room or {}).get("board") or "") if isinstance(room, dict) else ""
    return value or str(getattr(cfg, "board", "") or "team")


def settings(room) -> dict:
    """Настройки надзора комнаты: ``room["supervision"]`` поверх умолчаний.

    ``self_heal`` по умолчанию ВКЛ; выключение — явным ``false``.
    """
    room = room if isinstance(room, dict) else {}
    raw = room.get("supervision")
    raw = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULTS)
    for key, default in DEFAULTS.items():
        value = raw.get(key)
        if value is None:
            continue
        if isinstance(default, bool):
            out[key] = bool(value) if not isinstance(value, str) else value.strip().lower() not in ("0", "false", "нет", "off", "выкл")
        else:
            out[key] = max(0, _int(value, default))
    # Совместимость: плоские ключи комнаты.
    if room.get("supervision_self_heal") is not None:
        out["self_heal"] = bool(room.get("supervision_self_heal"))
    if room.get("supervision_enabled") is not None:
        out["enabled"] = bool(room.get("supervision_enabled"))
    out["max_attempts"] = max(1, min(10, int(out.get("max_attempts") or 3)))
    out["card_gap_s"] = min(86400, max(60, int(out.get("card_gap_s") or 7200)))
    out["pause_s"] = min(3600, max(10, int(out.get("pause_s") or 600)))
    return out


# ----------------------------------------------------------------- состояние ---

def state_dir(cfg, room_id: str) -> Path:
    base = getattr(cfg, "state_dir", None)
    if base is None:
        data_dir = getattr(cfg, "data_dir", None)
        if data_dir is not None:
            base = Path(data_dir) / "state"
        else:
            base = Path(getattr(cfg, "tmp_dir", None) or Path(".")) / "state"
    return Path(base) / str(room_id or "")


def state_path(cfg, room) -> Path:
    return state_dir(cfg, _room_id(room)) / STATE_FILE


def load_state(cfg, room) -> dict:
    room_id = _room_id(room)
    data = {}
    if room_id:
        try:
            data = sf.read_json(state_path(cfg, room), {}) or {}
        except Exception:                       # noqa: BLE001 - состояние вторично
            data = {}
    data = data if isinstance(data, dict) else {}
    roots = data.get("roots") if isinstance(data.get("roots"), dict) else {}
    events = data.get("events") if isinstance(data.get("events"), dict) else {}
    heals = data.get("heals") if isinstance(data.get("heals"), list) else []
    out = {"room": room_id, "roots": {}, "events": {}, "heals": list(heals),
           "loss_check": dict(data.get("loss_check") or {}) if isinstance(data.get("loss_check"), dict) else {},
           "updated_at": _int(data.get("updated_at"), 0)}
    for rid, value in roots.items():
        if isinstance(value, dict):
            out["roots"][str(rid)] = value
    for rid, items in events.items():
        if isinstance(items, list):
            out["events"][str(rid)] = [x for x in items if isinstance(x, dict)][-50:]
    return out


def save_state(cfg, room, state: dict) -> None:
    room_id = _room_id(room)
    if not room_id:
        return
    state = state if isinstance(state, dict) else {}
    state["room"] = room_id
    state["updated_at"] = int(time.time())
    # Держим файл компактным.
    state["heals"] = list(state.get("heals") or [])[-100:]
    for rid in list((state.get("events") or {})):
        evs = state["events"][rid]
        state["events"][rid] = [x for x in evs if isinstance(x, dict)][-50:]
    path = state_path(cfg, room)
    try:
        with sf.lock_for(path):
            path.parent.mkdir(parents=True, exist_ok=True)
            sf.write_json_atomic(path, state)
    except Exception:                           # noqa: BLE001 - состояние не должно ронять тик
        pass


def _node_state(state: dict, rid: str) -> dict:
    roots = state.setdefault("roots", {})
    node = roots.get(rid)
    if not isinstance(node, dict):
        node = {}
        roots[rid] = node
    for key, default in (("items", []), ("attempts", {}), ("pauses", {}), ("cards", {}),
                         ("dismissed", {}), ("restored", {}), ("heals", [])):
        if not isinstance(node.get(key), type(default)):
            node[key] = default
    return node


def _journal(cfg, room_id, text: str, *, root_id: str = "", kind: str = "supervision") -> None:
    """Запись в журнал комнаты (`journal.jsonl`) — формат как у ingest/critic_loop."""
    try:
        path = state_dir(cfg, room_id) / "journal.jsonl"
        with sf.lock_for(path):
            number = 0
            for event in sf.read_jsonl(path):
                ident = str(event.get("id") or "")
                if ident.startswith("j_") and ident[2:].isdigit():
                    number = max(number, int(ident[2:]))
            sf.append_jsonl(path, {"id": "j_%04d" % (number + 1), "room": str(room_id),
                                   "at": int(time.time()), "kind": kind, "actor": "supervision",
                                   "root_id": str(root_id or ""),
                                   "text": " ".join(str(text or "").split())[:600]})
    except Exception:                           # noqa: BLE001 - журнал вторичен
        pass


def _event(state: dict, rid: str, now: int, task_id: str, text: str) -> None:
    """Событие надзора для хронологии задачи (одно место — состояние)."""
    bucket = state.setdefault("events", {}).setdefault(str(rid), [])
    bucket.append({"at": int(now), "kind": "supervision", "task_id": str(task_id or rid),
                   "actor": "supervision", "text": " ".join(str(text or "").split())[:400]})
    if len(bucket) > 50:
        del bucket[:-50]


# ------------------------------------------------------------------ тексты ---

def is_service_text(text) -> bool:
    """Текст — служебный (архивировать/закрыть/перезапустить/заглушка), не вопрос владельцу."""
    raw = " ".join(str(text or "").split())
    return bool(raw) and bool(SERVICE_RE.search(raw))


def _hhmm(ts) -> str:
    stamp = _int(ts, 0)
    if not stamp:
        return ""
    return time.strftime("%H:%M", time.localtime(stamp))


def _short(text, limit: int = 80) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(1, limit - 1)].rstrip() + "…"


def _node_text(node, task=None) -> str:
    node = node if isinstance(node, dict) else {}
    parts = []
    for source in (node, task if isinstance(task, dict) else {}):
        for key in ("title", "summary_md", "text", "note", "last_failure_error",
                    "blocked_reason", "block_reason", "block_kind"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                parts.append(value.strip())
    for comment in node.get("comments") or []:
        if isinstance(comment, dict) and str(comment.get("text") or "").strip():
            parts.append(str(comment["text"]).strip())
    blocked = node.get("blocked") if isinstance(node.get("blocked"), dict) else {}
    for key in ("reason", "instruction", "title"):
        if str(blocked.get(key) or "").strip():
            parts.append(str(blocked[key]).strip())
    return " ".join(parts)


def _skill_names(task, node) -> list:
    values = []
    for source in (task if isinstance(task, dict) else {}, node if isinstance(node, dict) else {}):
        raw = source.get("skills")
        if isinstance(raw, (list, tuple)):
            values.extend(str(x).strip() for x in raw if str(x or "").strip())
        elif isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
            except (ValueError, TypeError):
                parsed = [p.strip() for p in raw.split(",") if p.strip()]
            if isinstance(parsed, list):
                values.extend(str(x).strip() for x in parsed if str(x or "").strip())
    out = []
    for name in values:
        if name and name not in out:
            out.append(name)
    return out


# ------------------------------------------------------ навыки: самолечение ---

def bundled_skill_dir(cfg, skill: str):
    """Каталог навыка в bundled-наборе Hermes: ``<hermes_home>/hermes-agent/skills/<кат>/<навык>``."""
    skill = str(skill or "").strip()
    if not skill or not _SKILL_NAME_RE.match(skill):
        return None
    root = Path(getattr(cfg, "hermes_home", "") or Path("."))
    base = root.joinpath(*_BUNDLED)
    try:
        if not base.is_dir():
            return None
    except OSError:
        return None
    candidates = []
    try:
        direct = base / skill
        if direct.is_dir() and (direct / "SKILL.md").is_file():
            candidates.append(direct)
        for category in sorted(base.iterdir(), key=lambda p: p.name.lower()):
            if not category.is_dir() or category.name.startswith("."):
                continue
            folder = category / skill
            if folder.is_dir() and (folder / "SKILL.md").is_file():
                candidates.append(folder)
    except OSError:
        return None
    return candidates[0] if candidates else None


def heal_missing_skill(cfg, profile, skills, now=None) -> list:
    """Скопировать недостающий навык из bundled-набора в профиль (ТОЛЬКО добавление).

    Каталог назначения создаётся, только если его ещё нет целиком: ничего не
    перезаписываем и не удаляем. Возвращает список записей журнала
    ``{skill, src, dst, copied, reason, rollback}`` — по каждой попытке.
    """
    profile = str(profile or "").strip()
    if not profile or not _PROFILE_RE.match(profile):
        return []
    profile_root = (Path(getattr(cfg, "hermes_home", "") or ".")
                    / ("skills" if profile == "default"
                       else str(Path("profiles") / profile / "skills")))
    out = []
    for skill in skills or []:
        skill = str(skill or "").strip()
        if not skill:
            continue
        try:
            if health.caps_mod.skill_present(cfg, profile, skill):
                out.append({"skill": skill, "src": "", "dst": "", "copied": False,
                            "reason": "навык уже есть", "rollback": ""})
                continue
        except Exception:                       # noqa: BLE001
            pass
        src = bundled_skill_dir(cfg, skill)
        if src is None:
            out.append({"skill": skill, "src": "", "dst": "", "copied": False,
                        "reason": "в bundled-наборе навыка нет", "rollback": ""})
            continue
        # Куда положить: сохраняем категорию bundled-набора (devops/sdlc-review).
        try:
            category = src.parent.name if src.parent != src.parent.parent and \
                src.parent.parent.name == "skills" else ""
        except Exception:                       # noqa: BLE001
            category = ""
        target_parent = profile_root / category if category else profile_root
        dst = target_parent / skill
        try:
            if dst.exists():
                out.append({"skill": skill, "src": str(src), "dst": str(dst), "copied": False,
                            "reason": "каталог назначения уже есть — не перезаписываем",
                            "rollback": ""})
                continue
            if target_parent.exists() and not target_parent.is_dir():
                out.append({"skill": skill, "src": str(src), "dst": str(dst), "copied": False,
                            "reason": "на месте каталога навыков файл", "rollback": ""})
                continue
            target_parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():                    # гонка: кто-то успел раньше — не трогаем
                out.append({"skill": skill, "src": str(src), "dst": str(dst), "copied": False,
                            "reason": "каталог назначения уже есть — не перезаписываем",
                            "rollback": ""})
                continue
            shutil.copytree(str(src), str(dst), dirs_exist_ok=False)
        except Exception as exc:                # noqa: BLE001 - одна копия не валит остальные
            out.append({"skill": skill, "src": str(src), "dst": str(dst), "copied": False,
                        "reason": "не удалось скопировать: %s" % _short(exc, 120), "rollback": ""})
            continue
        out.append({"skill": skill, "src": str(src), "dst": str(dst), "copied": True,
                    "reason": "", "rollback": "удалить каталог %s" % dst})
    return out


# ------------------------------------------------------------------ чтение ---

def _engine_read():
    try:
        from . import engine_read as mod
    except ImportError:  # pragma: no cover
        import engine_read as mod          # type: ignore
    return mod


def _engine_write():
    try:
        from . import engine_write as mod
    except ImportError:  # pragma: no cover
        import engine_write as mod        # type: ignore
    return mod


def _registry():
    try:
        from . import registry as mod
    except ImportError:  # pragma: no cover
        import registry as mod            # type: ignore
    return mod


def _tasks_board():
    try:
        from . import tasks_board as mod
    except ImportError:  # pragma: no cover
        import tasks_board as mod         # type: ignore
    return mod


def _autorun_policy():
    try:
        from . import autorun_policy as mod
    except ImportError:  # pragma: no cover
        import autorun_policy as mod      # type: ignore
    return mod


def _pid_alive(pid) -> bool:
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
            try:
                code = ctypes.c_ulong(0)
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                return bool(ok and code.value == 259)
            finally:
                kernel32.CloseHandle(handle)
        os.kill(value, 0)
        return True
    except Exception:                           # noqa: BLE001
        return False


def _request_detail(cfg, room, rec, rid):
    board = _room_board(room, cfg)
    extra = list((rec or {}).get("extra_cards") or [])
    answers = (rec or {}).get("answers") if isinstance((rec or {}).get("answers"), dict) else {}
    reader = _engine_read()
    try:
        return reader.request_detail(cfg, board, rid, room, extra, None, answers) or {}
    except TypeError:
        return reader.request_detail(cfg, board, rid, room, extra, answers=answers) or {}


def _column_for(cfg, room, rid, detail, status="") -> str:
    detail = detail if isinstance(detail, dict) else {}
    status = str(status or detail.get("status") or "")
    accepted = bool(detail.get("accepted"))
    archived = bool(detail.get("archived")) or status == "archived"
    try:
        return str(_tasks_board().column_for(cfg, room, rid, status=status, accepted=accepted,
                                             archived=archived, detail=detail) or "")
    except Exception:                           # noqa: BLE001
        if archived:
            return "archived"
        if accepted:
            return "done"
        if status in ("done", "review", "reviewing"):
            return "review"
        return "working"


def _task_map(cfg, room, board) -> dict:
    tenant = str((room or {}).get("tenant") or ("room:%s" % _room_id(room)))
    try:
        rows = _engine_read().tasks_of_tenant(cfg, board, tenant, limit=1000) or []
    except Exception:                           # noqa: BLE001
        return {}
    return {str(r.get("id")): r for r in rows if isinstance(r, dict) and r.get("id")}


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
    if raw in ("timed_out", "timeout"):
        return "timed_out"
    if raw in ("rate_limited", "ratelimited"):
        return "rate_limited"
    return raw


def _is_stale(task, node, now: int, stale_s: int) -> bool:
    task = task if isinstance(task, dict) else {}
    status = str(task.get("status") or (node or {}).get("status") or "").strip().lower()
    if status not in ("running", "claimed", "working"):
        return False
    pid = task.get("worker_pid")
    beat = _int(task.get("last_heartbeat_at"), 0)
    expires = _int(task.get("claim_expires"), 0)
    if pid not in (None, "") and not _pid_alive(pid):
        return True
    if beat and now - beat > stale_s:
        return True
    if expires and expires < now:
        return True
    if not beat and pid in (None, ""):
        started = _int(task.get("started_at"), 0) or _int((node or {}).get("started_at"), 0)
        if started and now - started > stale_s:
            return True
    return False


def _age(task, node, now: int):
    task = task if isinstance(task, dict) else {}
    for source, keys in ((task, ("started_at", "created_at")),
                         (node if isinstance(node, dict) else {}, ("started_at", "created_at"))):
        for key in keys:
            stamp = _int(source.get(key), 0)
            if stamp:
                return max(0, now - stamp)
    return None


def _fail_count(node, task) -> int:
    runs = list((node or {}).get("runs") or [])
    streak = 0
    for run in reversed(runs):
        if _run_outcome(run) in _FAIL_OUTCOMES:
            streak += 1
        else:
            break
    try:
        consecutive = int((task or {}).get("consecutive_failures") or 0)
    except (TypeError, ValueError):
        consecutive = 0
    last_error = bool(str((task or {}).get("last_failure_error") or
                          (node or {}).get("last_failure_error") or "").strip())
    return max(streak, consecutive if last_error else 0)


def _loop_counts(node, now: int) -> tuple:
    """Сколько перезапусков (reclaim) и возвратов на проверку за сутки."""
    reclaimed = review = 0
    for run in (node or {}).get("runs") or []:
        if not isinstance(run, dict):
            continue
        end = _int(run.get("ended_at"), 0) or _int(run.get("started_at"), 0)
        if end and now - end > 86400:
            continue
        outcome = _run_outcome(run)
        if outcome in ("reclaimed", "reclaim"):
            reclaimed += 1
        if outcome in ("review_requested", "rework", "reopened"):
            review += 1
    return reclaimed, review


def _ready_candidates(cfg, room, exclude: str, skills=None) -> list:
    try:
        found = health.ready_profiles(cfg, room, exclude=exclude, skills=skills or [])
    except Exception:                           # noqa: BLE001
        return []
    return [row for row in found or [] if isinstance(row, dict) and row.get("profile")]


# -------------------------------------------------------------- наблюдения ---

def _obs(kind: str, card_id: str, title: str, assignee: str, diag: dict, *,
         root_id: str, now: int, status: str = "", **extra) -> dict:
    cause = str(diag.get("cause") or health.CAUSE_UNKNOWN)
    item = {
        "card_id": str(card_id or ""),
        "title": _short(title, 120),
        "assignee": str(assignee or ""),
        "kind": kind,
        "cause": cause,
        "cause_label": health.cause_label(cause),
        "reason": str(diag.get("reason") or health.cause_label(cause)),
        "source": str(diag.get("source") or ""),
        "line": str(diag.get("line") or ""),
        "port": str(diag.get("port") or ""),
        "status": str(status or ""),
        "safe": bool(diag.get("safe")),
        "at": int(now),
        "action": "none",
        "action_label": "наблюдает",
        "result": "",
        "waiting": "",
        "attempts": 0,
        "card": "",
        "root_id": str(root_id or ""),
    }
    item.update(extra)
    return item


# ------------------------------------------------------- карточка руководителю ---

def _leader_card_body(room, root_id, root_title, item, entry, now) -> str:
    attempts = int((entry or {}).get("attempts") or 0)
    actions = list((entry or {}).get("actions") or [])
    tried = "; ".join(str(a) for a in actions[-5:]) or "без вмешательства (причина не из безопасного списка)"
    lines = [
        CARD_MARK,
        "Задача: «%s» (%s)" % (_short(root_title, 120), root_id),
        "Карточка: %s «%s»" % (item.get("card_id") or "—", item.get("title") or ""),
        "Исполнитель: %s" % (item.get("assignee") or "не назначен"),
        "Диагноз: %s — %s" % (item.get("cause_label") or "", item.get("reason") or ""),
        "Источник: %s" % (item.get("source") or "наблюдение"),
        "Что уже пробовал надзор (%d из %d): %s" % (
            attempts, int((settings(room) or {}).get("max_attempts") or 3), tried),
        "",
        "Что сделать руководителю:",
        "- разобрать ПРИЧИНУ остановки, а не саму задачу: починить навык/доступ/модель,",
        "  переназначить на готового исполнителя, перезапустить или пнуть критика;",
        "- добиться смены критика и итоговой сверки, если они не отработали;",
        "- служебное (архивировать/закрыть/перезапустить) решать самому и НЕ спрашивать",
        "  владельца; владельцу — только то, что правда требует его решения;",
        "- не откладывать: пока карточка стоит, надзор будет напоминать раз в 2 часа.",
        "",
        "Когда разберётесь — закройте эту карточку результатом: что было причиной и что сделано.",
    ]
    return "\n".join(lines)


def _leader_card_title(item) -> str:
    detail = item.get("title") or item.get("card_id") or ""
    label = item.get("cause_label") or ""
    tail = " — %s" % label if label else ""
    limit = max(20, 80 - len(CARD_TITLE_PREFIX) - len(tail))
    return CARD_TITLE_PREFIX + _short(detail, limit) + tail


# ------------------------------------------------------------------ действия ---

def _engine_call(engine, action: str, cfg, board, root_id, **kw) -> tuple:
    """Штатное действие движка; возвращает ``(ok, текст)`` без исключений."""
    try:
        if action == "reclaim":
            engine.card_reclaim(cfg, board, kw.get("task_id"), reason=kw.get("reason") or "надзор: зависший воркер")
            return True, "работа снята штатным reclaim"
        if action == "retry":
            res = engine.act(cfg, board, root_id, "retry", task_id=kw.get("task_id"))
            return True, str((res or {}).get("detail") or "перезапущено")[:160]
        if action == "reassign":
            res = engine.act(cfg, board, root_id, "reassign", task_id=kw.get("task_id"),
                             profile=kw.get("profile"))
            return True, "передано исполнителю %s" % kw.get("profile")
        if action == "comment":
            engine.act(cfg, board, root_id, "comment", task_id=kw.get("task_id") or root_id,
                       author=kw.get("author") or "", text=kw.get("text") or "Надзор руководителя")
            return True, "комментарий отправлен"
        if action in ("stop", "card_stop"):
            res = engine.card_stop(cfg, board, kw.get("task_id"), reason=kw.get("reason") or "надзор: стоп-кран петли",
                                   kind=kw.get("kind") or "needs_input") or {}
            ok = bool(res.get("ok", True)) if isinstance(res, dict) else bool(res)
            return ok, str((res or {}).get("status") or ("остановлено" if ok else "не удалось"))[:160]
    except Exception as exc:                    # noqa: BLE001 - отказ движка не валит тик
        return False, _short(exc, 180)
    return False, "неизвестное действие"


def _escalate(cfg, room, board, rid, node_state, state, item, entry, conf, now, engine) -> None:
    """Создать ОДНУ карточку руководителю «Разобрать остановку» (лимит 2 ч, политика)."""
    cause = str(item.get("cause") or health.CAUSE_UNKNOWN)
    key = "%s:%s" % (rid, cause)
    cards = node_state.setdefault("cards", {})
    last = cards.get(key) if isinstance(cards.get(key), dict) else {}
    if last and now - _int(last.get("at"), 0) < conf["card_gap_s"]:
        item.update(action="wait", action_label="ждёт руководителя",
                    waiting="карточка руководителю уже отправлена (%s)" % (last.get("card_id") or ""),
                    card=str(last.get("card_id") or ""))
        return
    leader = str((room or {}).get("orchestrator") or "").strip()
    if not leader:
        item.update(action="wait", action_label="ждёт руководителя",
                    waiting="в комнате не выбран руководитель")
        return
    ok_policy, why = True, "ok"
    policy = None
    try:
        policy = _autorun_policy()
        ok_policy, why = policy.may_autorun(cfg, room, rid, "supervision",
                                            detail={"id": rid}, now=now)
    except Exception:                           # noqa: BLE001 - политика вторична
        ok_policy, why = True, "ok"
    if not ok_policy:
        item.update(action="wait", action_label="ждёт руководителя",
                    waiting="карточка руководителю отложена политикой (%s)" % why)
        return
    title = _leader_card_title(item)
    body = _leader_card_body(room, rid, str(item.get("root_title") or ""), item, entry, now)
    cycle = now // max(60, conf["card_gap_s"])
    seed = hashlib.sha1(("%s|%s|%s" % (rid, cause, cycle)).encode("utf-8")).hexdigest()[:10]
    idem = "sup-%s-%s" % (rid, seed)
    try:
        card_id = str((engine or _engine_write()).create_child_card(
            cfg, room, board, rid, leader, title, body, "supervision", idem_key=idem) or "")
    except Exception as exc:                    # noqa: BLE001 - карточка не создалась — запишем
        item.update(action="wait", action_label="ждёт руководителя",
                    waiting="не удалось создать карточку руководителю: %s" % _short(exc, 140))
        return
    cards[key] = {"at": now, "card_id": card_id, "cause": cause, "title": title,
                  "attempts": int(entry.get("attempts") or 0)}
    entry["escalated_at"] = now
    try:
        policy.record(cfg, room, rid, "supervision", detail={"id": rid}, now=now) if policy else None
    except Exception:                           # noqa: BLE001
        pass
    try:
        _registry().add_extra_card(cfg, _room_id(room), rid,
                                   {"id": card_id, "kind": "supervision", "at": now})
    except Exception:                           # noqa: BLE001 - реестр вторичен
        pass
    _journal(cfg, _room_id(room), "Карточка руководителю: «%s» (%s)." % (title, card_id),
             root_id=rid)
    _event(state, rid, now, item.get("card_id") or rid,
           "Надзор: карточка руководителю «%s» (%s)" % (title, card_id))
    item.update(action="escalate", action_label="карточка руководителю",
                result="создана карточка %s" % card_id, waiting="ждёт разбора руководителя",
                card=card_id)


def _process_observation(cfg, room, board, rid, detail, node_state, state, item,
                         conf, now, engine, stats) -> None:
    """Одно наблюдение: пауза/самолечение/закрытие/эскалация. Меняет ``item`` на месте."""
    card_id = str(item.get("card_id") or "")
    cause = str(item.get("cause") or health.CAUSE_UNKNOWN)
    profile = str(item.get("assignee") or "")
    root_id = rid
    root_title = str(item.get("root_title") or "")
    entry_key = "%s:%s" % (card_id or rid, cause)
    attempts_map = node_state.setdefault("attempts", {})
    entry = attempts_map.get(entry_key)
    if not isinstance(entry, dict):
        entry = {"attempts": 0, "first_at": now, "last_at": now, "actions": []}
        attempts_map[entry_key] = entry
    # Новый цикл после долгой паузы (эскалация была больше 2 часов назад).
    if entry.get("escalated_at") and now - _int(entry.get("escalated_at"), 0) >= conf["card_gap_s"]:
        entry.update(attempts=0, actions=[], escalated_at=0)
    try:
        max_attempts = int(conf["max_attempts"])
    except (TypeError, ValueError):
        max_attempts = 3
    attempts = _int(entry.get("attempts"), 0)
    item["attempts"] = attempts

    def action_record(action: str, result: str):
        nonlocal attempts
        attempts += 1
        entry["attempts"] = attempts
        entry["last_at"] = now
        entry.setdefault("actions", []).append("%s: %s" % (action, _short(result, 140)))
        item["attempts"] = attempts
        item["result"] = result

    # 1) служебная блокировка/вопрос — закрываем, владельцу не показываем.
    if item.get("kind") == "service" or (cause == health.CAUSE_NEEDS_HUMAN and item.get("service")):
        item.update(action="dismiss", action_label="закрыто надзором",
                    result="закрыто: %s" % (item.get("reason") or "служебное"),
                    waiting="")
        stats["dismissed"] = int(stats.get("dismissed") or 0) + 1
        return

    # 2) ждёт решения человека (настоящий вопрос) — не трогаем, не считаем попыткой.
    if cause == health.CAUSE_NEEDS_HUMAN:
        item.update(action="wait", action_label="ждёт вашего решения",
                    waiting="ждёт решения человека")
        return

    # 3) лимит провайдера / проверка по кругу — пауза с таймером возврата, не петля.
    if cause in (health.CAUSE_PROVIDER_LIMIT, health.CAUSE_REVIEW_LOOP):
        pauses = node_state.setdefault("pauses", {})
        pause = pauses.get(card_id or rid)
        pause = pause if isinstance(pause, dict) else {}
        until = _int(pause.get("until"), 0)
        if pause and until and now < until:
            item.update(action="pause", action_label="пауза с таймером",
                        result="пауза до %s" % _hhmm(until), waiting="",
                        attempts=_int(pause.get("attempt"), attempts))
            return
        action_text = ""
        if pause and until and now >= until:
            # Таймер вышел: одна попытка штатного возврата, затем новая пауза.
            if attempts >= max_attempts:
                _escalate(cfg, room, board, rid, node_state, state, item, entry, conf, now, engine)
                return
            ok, res = _engine_call(engine, "retry", cfg, board, root_id,
                                   task_id=card_id or none_id(root_id))
            action_record("retry", "таймер вышел, повтор: %s" % res if ok else
                          "таймер вышел, повтор не удался: %s" % res)
            action_text = "повтор после паузы"
        delay = min(conf["pause_s"] * (2 ** min(attempts, 4)), int(conf.get("pause_max_s") or 3600))
        pauses[card_id or rid] = {"until": now + delay, "attempt": attempts, "at": now,
                                  "cause": cause}
        item.update(action="pause", action_label="пауза с таймером",
                    result=(action_text + "; " if action_text else "") +
                           "пауза до %s" % _hhmm(now + delay),
                    waiting="", attempts=attempts)
        item["waiting"] = "возврат в %s" % _hhmm(now + delay)
        if not action_text:
            _journal(cfg, _room_id(room),
                     "Лимит провайдера у карточки %s: пауза до %s, затем повтор."
                     % (card_id or rid, _hhmm(now + delay)), root_id=rid)
            _event(state, rid, now, card_id or rid,
                   "Надзор: пауза до %s — %s" % (_hhmm(now + delay), item.get("cause_label")))
            stats["paused"] = int(stats.get("paused") or 0) + 1
        return

    # 4) самолечение выключено настройкой комнаты — сразу к руководителю (не петля).
    if not conf.get("self_heal"):
        item.update(action="wait", action_label="самолечение выключено",
                    result="самолечение выключено (supervision.self_heal=false)",
                    waiting="нужно вмешательство руководителя")
        _escalate(cfg, room, board, rid, node_state, state, item, entry, conf, now, engine)
        return

    # 5) нет навыка — копируем bundled-каталог (только добавление), затем 1 перезапуск.
    if cause == health.CAUSE_MISSING_SKILL:
        if attempts == 0:
            skills = _skill_names(None, {})  # заполним ниже из readiness
            try:
                read = health.caps_mod.skill_readiness(cfg, profile, item.get("skills") or [])
                skills = list(read.get("missing") or [])
            except Exception:                   # noqa: BLE001
                skills = []
            healed = heal_missing_skill(cfg, profile, skills, now=now)
            copied = [h for h in healed if h.get("copied")]
            for row in healed:
                if row.get("copied"):
                    record = {"at": now, "root_id": rid, "card_id": card_id,
                              "profile": profile, "skill": row.get("skill"),
                              "src": row.get("src"), "dst": row.get("dst"),
                              "action": "copy_skill", "rollback": row.get("rollback")}
                    state.setdefault("heals", []).append(record)
                    node_state.setdefault("heals", []).append(record)
                    _journal(cfg, _room_id(room),
                             "Навык %s скопирован в профиль %s: %s (откат: %s)."
                             % (row.get("skill"), profile, row.get("dst"), row.get("rollback")),
                             root_id=rid)
                    _event(state, rid, now, card_id or rid,
                           "Надзор: навык %s скопирован в профиль %s" % (row.get("skill"), profile))
                else:
                    _journal(cfg, _room_id(room),
                             "Навык %s для профиля %s не скопирован: %s."
                             % (row.get("skill"), profile, row.get("reason")), root_id=rid)
            if copied:
                ok, res = _engine_call(engine, "retry", cfg, board, root_id,
                                       task_id=card_id or root_id)
                action_record("copy_skill", "скопирован навык %s; перезапуск: %s"
                              % (", ".join(str(h.get("skill")) for h in copied), res))
                item.update(action="copy_skill", action_label="навык скопирован, перезапуск",
                            result=item["result"])
                stats["healed"] = int(stats.get("healed") or 0) + 1
                return
            if attempts >= max_attempts:
                _escalate(cfg, room, board, rid, node_state, state, item, entry, conf, now, engine)
                return
        # Другого выхода нет — готовый исполнитель того же назначения.
        if attempts < max_attempts:
            ready = _ready_candidates(cfg, room, exclude=profile, skills=item.get("skills") or [])
            if ready:
                target = str(ready[0].get("profile") or "")
                ok, res = _engine_call(engine, "reassign", cfg, board, root_id,
                                       task_id=card_id or root_id, profile=target)
                action_record("reassign", "передано готовому исполнителю %s: %s" % (target, res))
                item.update(action="reassign", action_label="переназначено",
                            result=item["result"])
                if ok:
                    stats["healed"] = int(stats.get("healed") or 0) + 1
                    return
        _escalate(cfg, room, board, rid, node_state, state, item, entry, conf, now, engine)
        return

    # 6) зависший воркер / устаревший claim — штатный reclaim один раз.
    if cause == health.CAUSE_STALE_CLAIM:
        if attempts == 0:
            ok, res = _engine_call(engine, "reclaim", cfg, board, root_id,
                                   task_id=card_id or root_id,
                                   reason="надзор: зависший воркер (устаревший claim)")
            action_record("reclaim", res if ok else "reclaim не удался: %s" % res)
            item.update(action="reclaim", action_label="снят зависший воркер",
                        result=item["result"])
            stats["healed"] = int(stats.get("healed") or 0) + 1
            _journal(cfg, _room_id(room), "Зависший воркер карточки %s снят штатным reclaim."
                     % (card_id or rid), root_id=rid)
            _event(state, rid, now, card_id or rid, "Надзор: снят зависший воркер (reclaim)")
            return
        if attempts < max_attempts:
            ready = _ready_candidates(cfg, room, exclude=profile, skills=item.get("skills") or [])
            if ready:
                target = str(ready[0].get("profile") or "")
                ok, res = _engine_call(engine, "reassign", cfg, board, root_id,
                                       task_id=card_id or root_id, profile=target)
                action_record("reassign", "передано %s: %s" % (target, res))
                item.update(action="reassign", action_label="переназначено", result=item["result"])
                return
        _escalate(cfg, room, board, rid, node_state, state, item, entry, conf, now, engine)
        return

    # 7) воркер умер без причины / причина не распознана — сразу карточка руководителю.
    if cause in (health.CAUSE_WORKER_DIED, health.CAUSE_UNKNOWN) and not item.get("has_evidence"):
        _escalate(cfg, room, board, rid, node_state, state, item, entry, conf, now, engine)
        return

    # 8) критик / итоговая сверка не отработали смену — пинок (комментарий + перезапуск).
    if cause in (health.CAUSE_CRITIC_MISSED, health.CAUSE_FINAL_CHECK_MISSED, health.CAUSE_EMPTY_WAIT):
        if attempts < max_attempts:
            who = str((room or {}).get("orchestrator") or "").strip()
            target = card_id or root_id
            nudge_text = ("Надзор руководителя: %s — отработайте смену и доведите до результата."
                          % (item.get("cause_label") or "сотрудник не отработал"))
            if cause == health.CAUSE_EMPTY_WAIT:
                nudge_text = ("Надзор руководителя: руководитель остановился без объяснения — "
                              "продолжите работу и назовите, чего ждёте.")
            ok, res = _engine_call(engine, "comment", cfg, board, root_id, task_id=target,
                                   author=who, text=nudge_text)
            extra = ""
            status = str(item.get("status") or "").lower()
            if card_id and status in ("failed", "crashed", "blocked", "scheduled", "todo",
                                      "ready", "review"):
                ok2, res2 = _engine_call(engine, "retry", cfg, board, root_id, task_id=card_id)
                extra = "; " + ("перезапуск: %s" % res2 if ok2 else "перезапуск не удался")
            action_record("nudge", "пинок: %s%s" % (res, extra))
            item.update(action="nudge", action_label="пинок сотруднику", result=item["result"])
            stats["healed"] = int(stats.get("healed") or 0) + 1
            _journal(cfg, _room_id(room), "Пинок: %s (%s)." % (item.get("cause_label"), target),
                     root_id=rid)
            _event(state, rid, now, target, "Надзор: пинок — %s" % (item.get("cause_label") or ""))
            return
        _escalate(cfg, room, board, rid, node_state, state, item, entry, conf, now, engine)
        return

    # 9) неготовый исполнитель — переназначение на готового (если есть), иначе эскалация.
    if cause == health.CAUSE_NOT_READY:
        if attempts < max_attempts:
            ready = _ready_candidates(cfg, room, exclude=profile, skills=item.get("skills") or [])
            if ready and attempts == 0:
                target = str(ready[0].get("profile") or "")
                ok, res = _engine_call(engine, "reassign", cfg, board, root_id,
                                       task_id=card_id or root_id, profile=target)
                action_record("reassign", "передано готовому исполнителю %s: %s" % (target, res))
                item.update(action="reassign", action_label="переназначено",
                            result=item["result"])
                if ok:
                    return
                return
        _escalate(cfg, room, board, rid, node_state, state, item, entry, conf, now, engine)
        return

    # 10) остальные безопасные причины — штатный перезапуск, не больше 3 попыток.
    # 1.18.0 (A2): петля reclaimed ≥3 за сутки → стоп-кран: карточка ставится на
    # паузу (block), а не возвращается в очередь.
    if cause == health.CAUSE_RECLAIMED_LOOP:
        try:
            from . import loop_guard as _loops
        except ImportError:                     # pragma: no cover
            import loop_guard as _loops         # type: ignore
        limit = int(conf.get("loop_limit") or 3)
        info = _loops.should_block(getattr(cfg, "kanban_db", lambda b: None)(board)
                                   if callable(getattr(cfg, "kanban_db", None)) else None,
                                   card_id, now=now, limit=limit)
        if info.get("block") or attempts >= max_attempts:
            ok, res = _engine_call(engine, "card_stop", cfg, board, root_id,
                                   task_id=card_id or root_id,
                                   reason=info.get("reason") or "надзор: петля перезапусков",
                                   kind="needs_input")
            action_record("block", "стоп-кран: %s (%s)" % (info.get("reason") or "петля", res))
            item.update(action="block", action_label="стоп-кран петли",
                        result=item["result"], waiting="карточка остановлена, нужен разбор")
            try:
                _loops.record_block(cfg, _room_id(room), card_id, info, now=now)
            except Exception:                   # noqa: BLE001
                pass
            stats["paused"] = int(stats.get("paused") or 0) + 1
            _journal(cfg, _room_id(room),
                     "Стоп-кран: карточка %s остановлена (%d возвратов/перезапусков за сутки)."
                     % (card_id or root_id, _int(info.get("count"))), root_id=rid)
            _event(state, rid, now, card_id or rid,
                   "Надзор: стоп-кран петли — карточка остановлена")
            return
    if cause in (health.CAUSE_WORKER_DIED, health.CAUSE_NOT_TAKEN, health.CAUSE_RECLAIMED_LOOP):
        if attempts < max_attempts:
            ok, res = _engine_call(engine, "retry", cfg, board, root_id,
                                   task_id=card_id or root_id)
            action_record("retry", "перезапуск (попытка %d из %d): %s"
                          % (attempts, max_attempts, res))
            item.update(action="retry", action_label="перезапуск",
                        result=item["result"])
            if ok:
                stats["healed"] = int(stats.get("healed") or 0) + 1
                _journal(cfg, _room_id(room),
                         "Перезапуск карточки %s (попытка %d из %d): %s."
                         % (card_id or rid, attempts, max_attempts, _short(res, 140)),
                         root_id=rid)
                _event(state, rid, now, card_id or rid,
                       "Надзор: перезапуск (попытка %d) — %s" % (attempts, item.get("reason")))
            return
        _escalate(cfg, room, board, rid, node_state, state, item, entry, conf, now, engine)
        return
    _escalate(cfg, room, board, rid, node_state, state, item, entry, conf, now, engine)


def none_id(value) -> str:
    return str(value or "")


# ------------------------------------------------------- служебные закрытия ---

def _dismiss(state, node_state, rid, kind: str, ident: str, text: str, reason: str,
             now: int, cfg=None, room=None) -> dict:
    key = "%s:%s" % (kind, ident)
    dismissed = node_state.setdefault("dismissed", {})
    if key in dismissed and isinstance(dismissed[key], dict):
        return dismissed[key]               # уже закрыто — не переписываем время
    label = CLOSED_LABEL % reason
    entry = {"key": key, "kind": kind, "id": str(ident), "card_id": str(ident) if kind == "card" else "",
             "root_id": str(rid), "text": _short(text, 200), "reason": reason,
             "label": label, "at": int(now), "actions": [dict(RESTORE_ACTION)]}
    dismissed[key] = entry
    if cfg is not None:
        _journal(cfg, _room_id(room), "Закрыто надзором: %s (%s)." % (_short(text, 120), reason),
                 root_id=rid)
        _event(state, rid, now, ident if kind == "card" else rid,
               "Надзор: закрыто — %s" % _short(text, 120))
    return entry


# --------------------------------------------------------------------- тик ---

def tick(cfg, room, now=None, engine=None) -> dict:
    """Один проход надзора по комнате (вызывает `watcher.supervision_tick_once`).

    Никаких LLM: только чтение доски/журналов/готовности и штатные команды
    `engine_write` (те же, что у кнопок). Возвращает сводку прохода.
    """
    now = int(time.time() if now is None else now)
    room = room if isinstance(room, dict) else {"id": str(room or "")}
    room_id = _room_id(room)
    board = _room_board(room, cfg)
    conf = settings(room)
    stats = {"checked": 0, "roots": 0, "noticed": 0, "healed": 0, "escalated": 0,
             "paused": 0, "dismissed": 0, "skipped": 0, "errors": 0, "at": now}
    if not room_id or not conf.get("enabled"):
        return stats
    state = load_state(cfg, room)
    try:
        records = _registry().list_requests(cfg, room_id, limit=500) or []
    except Exception:                           # noqa: BLE001
        stats["errors"] += 1
        return stats
    engine = engine or _engine_write()
    # 1.18.0 (F): доля потерь за сутки > порога → надзор сам поднимает флаг и разбирает
    # причину (детерминированно, без модели).
    try:
        from . import spend_full as _spend
    except ImportError:                         # pragma: no cover
        import spend_full as _spend             # type: ignore
    try:
        tenant = str(room.get("tenant") or ("room:%s" % room_id))
        loss = _spend.loss_share(cfg, board, tenant=tenant, since=now - 24 * 3600)
        limit_pct = int(conf.get("loss_limit_pct") or 20)
        flagged = bool(loss.get("available") and int(loss.get("percent") or 0) > limit_pct)
        top = [t for t in (loss.get("top") or []) if isinstance(t, dict)]
        analysis = ""
        if flagged:
            parts = ["%s — %d ток. ($%.2f)" % (t.get("label") or t.get("type"),
                                               _int(t.get("loss_tokens")),
                                               _num(t.get("loss_cost_usd")))
                     for t in top[:3]]
            analysis = ("Доля потерь %d %% за сутки (порог %d %%): %d из %d токенов, $%.2f. "
                        "Больше всего теряют: %s. Причины: повторные и пустые запуски "
                        "карточек (reclaimed / rate_limited / crashed / запуски без "
                        "новых входов)." % (
                            int(loss.get("percent") or 0), limit_pct,
                            _int(loss.get("loss_tokens")), _int(loss.get("tokens")),
                            _num(loss.get("loss_cost_usd")),
                            "; ".join(parts) if parts else "исполнение карточек"))
        prev = state.get("loss_check") if isinstance(state.get("loss_check"), dict) else {}
        state["loss_check"] = {
            "at": now, "available": bool(loss.get("available")),
            "percent": int(loss.get("percent") or 0), "limit_pct": limit_pct,
            "flagged": flagged, "tokens": _int(loss.get("tokens")),
            "loss_tokens": _int(loss.get("loss_tokens")),
            "cost_usd": _num(loss.get("cost_usd")),
            "loss_cost_usd": _num(loss.get("loss_cost_usd")),
            "share": _num(loss.get("share")), "top": top[:5],
            "text": analysis or ("Доля потерь %d %% за сутки — в пределах порога %d %%."
                                  % (int(loss.get("percent") or 0), limit_pct)),
            "analysis": analysis,
        }
        if flagged and not prev.get("flagged"):
            _journal(cfg, room_id, "Флаг потерь: " + analysis, root_id="", kind="supervision")
            stats["loss_flagged"] = int(stats.get("loss_flagged") or 0) + 1
    except Exception:                           # noqa: BLE001 - разбор потерь вторичен
        pass
    for rec in records:
        if not isinstance(rec, dict):
            continue
        rid = str(rec.get("root_id") or "")
        if not rid:
            continue
        stats["roots"] += 1
        # 1.18.0 (B): корень на паузе — надзор молчит (новые карточки не создаются).
        try:
            from . import root_control as _root_ctl
        except ImportError:                     # pragma: no cover
            import root_control as _root_ctl    # type: ignore
        if _root_ctl.is_paused(cfg, room, rid):
            stats["paused"] = int(stats.get("paused") or 0) + 1
            stats["skipped"] += 1
            continue
        try:
            res = _tick_root(cfg, room, board, rec, state, conf, now, engine)
        except Exception as exc:                # noqa: BLE001 - один корень не валит проход
            stats["errors"] += 1
            stats["last_error"] = _short(exc, 200)
            continue
        for key in ("checked", "noticed", "healed", "escalated", "paused", "dismissed", "skipped"):
            stats[key] += int(res.get(key) or 0)
    save_state(cfg, room, state)
    return stats


def _tick_root(cfg, room, board, rec, state, conf, now, engine) -> dict:
    room_id = _room_id(room)
    rid = str(rec.get("root_id") or "")
    stats = {"checked": 0, "noticed": 0, "healed": 0, "escalated": 0, "paused": 0,
             "dismissed": 0, "skipped": 0}
    detail = _request_detail(cfg, room, rec, rid)
    if not isinstance(detail, dict) or not detail:
        stats["errors"] = 1
        return stats
    node_state = _node_state(state, rid)
    node_state["checked_at"] = now
    status = str(detail.get("status") or "")
    accepted = bool(detail.get("accepted"))
    archived = bool(detail.get("archived")) or status == "archived"
    column = _column_for(cfg, room, rid, detail, status)
    node_state["column"] = column
    # «Замри»: в «На проверке/Готово/Архиве» надзор молчит — ни действий, ни записей.
    if column in FROZEN_COLUMNS:
        node_state.update(active=False, frozen=column, items=[])
        stats["skipped"] += 1
        return stats
    nodes = [n for n in detail.get("tree") or []
             if isinstance(n, dict) and n.get("id")]
    open_nodes = [n for n in nodes if str(n.get("status") or "").strip().lower() not in CLOSED_STATUSES]
    open_items = bool(detail.get("open_questions") or detail.get("decisions") or detail.get("next_steps"))
    if not open_nodes and not open_items:
        node_state.update(active=False, all_done=True, items=[])
        stats["skipped"] += 1
        return stats
    node_state["active"] = True
    node_state.pop("frozen", None)
    node_state.pop("all_done", None)
    tasks = _task_map(cfg, room, board)
    root_title = str(detail.get("title_short") or detail.get("title") or rec.get("title") or rid)
    root_node = next((n for n in nodes if str(n.get("id")) == rid), {})
    observations: list = []
    seen: set = set()

    def add(item):
        key = "%s:%s:%s" % (item.get("card_id"), item.get("cause"), item.get("kind"))
        if key in seen:
            return
        seen.add(key)
        observations.append(item)

    # Служебные вопросы задачи — закрываем (владельцу не показываем).
    for question in list(detail.get("open_questions") or []):
        if not isinstance(question, dict):
            continue
        qid = str(question.get("id") or "")
        text = " ".join(str(question.get("text") or question.get("question_text") or "").split())
        if qid and is_service_text(text):
            restored = node_state.setdefault("restored", {})
            if ("question:%s" % qid) not in restored:
                entry = _dismiss(state, node_state, rid, "question", qid, text,
                                 "служебный вопрос — решения человека не требует", now, cfg, room)
                if entry.get("at") == now:
                    stats["dismissed"] += 1

    for node in nodes:
        cid = str(node.get("id") or "")
        st = str(node.get("status") or "").strip().lower()
        task = tasks.get(cid) or {}
        is_root = cid == rid
        if st in CLOSED_STATUSES:
            continue
        title = str(node.get("title") or task.get("title") or "")
        assignee = str(node.get("assignee") or task.get("assignee") or "")
        runs = list(node.get("runs") or [])
        text = _node_text(node, task)
        restored = node_state.setdefault("restored", {})
        base_extra = {"root_title": root_title,
                      "skills": _skill_names(task, node)}
        # 1) служебная блокировка (заглушка initial_status, «архивировать/закрыть») — закрываем.
        if st in ("blocked", "scheduled") and is_service_text(text):
            if ("card:%s" % cid) not in restored:
                _dismiss(state, node_state, rid, "card", cid, text,
                         "неактуальная карточка без решения (служебная блокировка)",
                         now, cfg, room)
            diag = {"cause": health.CAUSE_NEEDS_HUMAN, "reason": "служебная блокировка закрыта надзором",
                    "source": "supervision", "line": "", "port": "", "safe": False}
            item = _obs("service", cid, title, assignee, diag, root_id=rid, now=now, status=st,
                        **base_extra)
            item["service"] = True
            item["action"] = "dismiss"
            item["action_label"] = "закрыто надзором"
            item["result"] = "закрыто: неактуальная карточка без решения"
            add(item)
            continue
        # 2) зависший воркер / устаревший claim.
        if st in ("running", "claimed", "working"):
            if _is_stale(task, node, now, conf["stale_s"]):
                diag = health.classify_cause(cfg, assignee, task, runs, stale=True, status=st,
                                             skills=base_extra["skills"])
                item = _obs("stale_claim", cid, title, assignee, diag, root_id=rid, now=now,
                            status=st, **base_extra)
                add(item)
            continue
        # 3) падения / лимит / таймаут / петли.
        failures = _fail_count(node, task)
        last_error = str(node.get("last_failure_error") or task.get("last_failure_error") or "")
        node_error = node.get("error")
        error_text = ""
        if isinstance(node_error, dict):
            error_text = str(node_error.get("message") or "")
        failing = (st in ("failed", "crashed", "timed_out", "rate_limited") or failures >= 1
                   or bool(last_error.strip()) or bool(error_text.strip()))
        reclaimed, reviews = _loop_counts(node, now)
        if failing:
            log_info = None
            diag = health.classify_cause(cfg, assignee, task, runs, text=error_text or last_error,
                                         status=st, skills=base_extra["skills"], log_info=log_info)
            role = str(node.get("role") or "")
            is_critic = role == "critic" or title.startswith("Критика ответа")
            is_final = title.startswith("Итоговая сверка")
            cause = diag.get("cause")
            # 1.18.0 (A2): rate_limited — пауза с таймером, не новый запуск.
            if st == "rate_limited" and cause != health.CAUSE_PROVIDER_LIMIT:
                diag = dict(diag, cause=health.CAUSE_PROVIDER_LIMIT,
                            label=health.cause_label(health.CAUSE_PROVIDER_LIMIT),
                            reason="лимит провайдера: карточка остановлена — пауза с таймером")
                cause = diag.get("cause")
            has_evidence = bool(diag.get("line") or diag.get("reason") not in
                                ("", health.UNKNOWN_REASON, "воркер умер без причины"))
            if cause == health.CAUSE_WORKER_DIED and has_evidence:
                # «воркер упал: <строка>» — причина названа, но класс тот же.
                has_evidence = True
            if is_critic and cause not in (health.CAUSE_NEEDS_HUMAN, health.CAUSE_MISSING_SKILL):
                diag = dict(diag, cause=health.CAUSE_CRITIC_MISSED,
                            label=health.cause_label(health.CAUSE_CRITIC_MISSED),
                            reason="критик не отработал смену — %s" % diag.get("reason"))
            elif is_final and cause not in (health.CAUSE_NEEDS_HUMAN, health.CAUSE_MISSING_SKILL):
                diag = dict(diag, cause=health.CAUSE_FINAL_CHECK_MISSED,
                            label=health.cause_label(health.CAUSE_FINAL_CHECK_MISSED),
                            reason="итоговая сверка не отработала — %s" % diag.get("reason"))
            item = _obs("failed" if not is_critic and not is_final else (
                "critic_missed" if is_critic else "final_check_missed"),
                cid, title, assignee, diag, root_id=rid, now=now, status=st,
                has_evidence=has_evidence, failures=failures, **base_extra)
            add(item)
            continue
        if reclaimed >= 3:
            diag = {"cause": health.CAUSE_RECLAIMED_LOOP,
                    "reason": "карточка перезапускалась по кругу (%d раз за сутки)" % reclaimed,
                    "source": "task_runs", "line": "", "port": "", "safe": True}
            item = _obs("reclaimed_loop", cid, title, assignee, diag, root_id=rid, now=now,
                        status=st, **base_extra)
            add(item)
            continue
        if reviews >= 3:
            diag = {"cause": health.CAUSE_REVIEW_LOOP,
                    "reason": "карточка возвращалась на проверку/доработку %d раз за сутки" % reviews,
                    "source": "task_runs", "line": "", "port": "", "safe": True}
            item = _obs("review_loop", cid, title, assignee, diag, root_id=rid, now=now,
                        status=st, **base_extra)
            add(item)
            continue
        # 4) ready/todo, которые никто не берёт дольше порога.
        if not is_root and st in ("ready", "todo", "triage", "queued", "scheduled"):
            age = _age(task, node, now)
            if age is not None and age >= conf["take_timeout_s"]:
                diag = health.classify_cause(cfg, assignee, task, runs, not_taken=True, status=st,
                                             skills=base_extra["skills"])
                item = _obs("not_taken", cid, title, assignee, diag, root_id=rid, now=now,
                            status=st, **base_extra)
                add(item)
            continue
        # 5) пустое «ждёт ответа руководителя» дольше порога.
        if is_root and st in ("blocked", "triage"):
            reason_text = str(node.get("summary_md") or "").strip() or error_text.strip()
            if not error_text.strip() and not reason_text:
                age = _age(task, node, now)
                if age is not None and age >= conf["empty_wait_s"]:
                    diag = {"cause": health.CAUSE_EMPTY_WAIT,
                            "reason": "руководитель остановился без объяснения дольше порога",
                            "source": "tasks", "line": "", "port": "", "safe": True}
                    item = _obs("empty_wait", cid, title, assignee, diag, root_id=rid, now=now,
                                status=st, **base_extra)
                    add(item)
            continue
        # 6) blocked, ждёт решения человека (настоящий вопрос/одобрение).
        if st in ("blocked", "scheduled"):
            diag = health.classify_cause(cfg, assignee, task, runs, status=st,
                                         block_kind=str(node.get("block_kind") or task.get("block_kind") or ""),
                                         skills=base_extra["skills"])
            if diag.get("cause") == health.CAUSE_NEEDS_HUMAN:
                item = _obs("blocked", cid, title, assignee, diag, root_id=rid, now=now,
                            status=st, **base_extra)
                add(item)

    # Критик/итоговая сверка не отработали смену, хотя свод готов.
    try:
        syn = detail.get("synthesis") if isinstance(detail.get("synthesis"), dict) else {}
        critic_info = detail.get("critic") if isinstance(detail.get("critic"), dict) else {}
        critic_enabled = bool(critic_info.get("enabled", bool((room or {}).get("critic_pass"))))
        if syn.get("state") == "ready" and critic_enabled and str(room.get("critic") or "").strip():
            critic_cards = [n for n in nodes if (str(n.get("role") or "") == "critic"
                                                or str(n.get("title") or "").startswith("Критика ответа"))]
            last_critic = None
            for n in critic_cards:
                if str(n.get("status") or "") not in CLOSED_STATUSES:
                    last_critic = n
            if last_critic is None and not any(
                    str(n.get("status") or "") in CLOSED_STATUSES for n in critic_cards):
                diag = {"cause": health.CAUSE_CRITIC_MISSED,
                        "reason": "свод готов, но критик не выходил на смену",
                        "source": "detail.critic", "line": "", "port": "", "safe": True}
                item = _obs("critic_missed", "", "Критик не отработал смену", "",
                            diag, root_id=rid, now=now, status="todo", **{"root_title": root_title})
                add(item)
    except Exception:                           # noqa: BLE001 - критик вторичен
        pass

    # Обработка наблюдений: действия, пауза, закрытие, эскалация.
    items = []
    for item in observations:
        item.setdefault("root_title", root_title)
        _process_observation(cfg, room, board, rid, detail, node_state, state, item,
                             conf, now, engine, stats)
        items.append(item)
    node_state["items"] = items
    node_state["events_at"] = now
    did = [it for it in items if it.get("action") in ("retry", "reclaim", "copy_skill", "reassign", "nudge", "escalate")]
    wait = [str(it.get("waiting") or "") for it in items if it.get("waiting")]
    result_text = "; ".join(str(it.get("result") or "") for it in did if it.get("result"))
    node_state["summary"] = {
        "at": now,
        "noticed": len(items),
        "did": len(did),
        "result": _short(result_text, 300) if result_text else "ничего не делал",
        "waiting": _short("; ".join(wait), 300),
    }
    stats["checked"] += 1
    stats["noticed"] += len(items)
    stats["escalated"] += sum(1 for it in items if it.get("action") == "escalate")
    stats["paused"] = sum(1 for it in items if it.get("action") == "pause")
    # «healed/paused/dismissed/escalated» считаются в _process_observation.
    return stats


# ------------------------------------------------------------- вид в детали ---

def _closed_entries(cfg, room, rid, detail, node_state, now) -> list:
    """Закрытые надзором пункты: записанные + вычислимые служебные (без записи на чтении)."""
    restored = node_state.get("restored") if isinstance(node_state.get("restored"), dict) else {}
    dismissed = node_state.get("dismissed") if isinstance(node_state.get("dismissed"), dict) else {}
    out: dict = {}
    for key, entry in dismissed.items():
        if isinstance(entry, dict) and str(entry.get("root_id") or rid) == rid:
            if key in restored:
                continue
            row = dict(entry)
            row["label"] = str(row.get("label") or CLOSED_LABEL % (row.get("reason") or ""))
            row["actions"] = [dict(RESTORE_ACTION)]
            out[key] = row
    for node in list((detail or {}).get("tree") or []) + list((detail or {}).get("subtasks") or []):
        if not isinstance(node, dict):
            continue
        cid = str(node.get("id") or node.get("card_id") or "")
        if not cid:
            continue
        status = str(node.get("status") or "").strip().lower()
        if status not in ("blocked", "scheduled"):
            continue
        text = _node_text(node)
        if not is_service_text(text):
            continue
        key = "card:%s" % cid
        if key in restored or key in out:
            continue
        out[key] = {"key": key, "kind": "card", "id": cid, "card_id": cid,
                    "root_id": rid, "text": _short(text, 200),
                    "reason": "неактуальная карточка без решения (служебная блокировка)",
                    "label": CLOSED_LABEL % "неактуальная карточка без решения",
                    "at": int(now), "actions": [dict(RESTORE_ACTION)]}
    for source in (detail.get("open_questions") or [], detail.get("questions_open") or []):
        for question in source:
            if not isinstance(question, dict):
                continue
            qid = str(question.get("id") or "")
            text = " ".join(str(question.get("text") or question.get("question_text") or "").split())
            if not qid or not is_service_text(text):
                continue
            key = "question:%s" % qid
            if key in restored or key in out:
                continue
            out[key] = {"key": key, "kind": "question", "id": qid, "card_id": "",
                        "root_id": rid, "text": _short(text, 200),
                        "reason": "служебный вопрос — решения человека не требует",
                        "label": CLOSED_LABEL % "служебный вопрос",
                        "at": int(now), "actions": [dict(RESTORE_ACTION)]}
    return list(out.values())


def _live_items(cfg, room, rid, detail, now) -> list:
    """Живой снимок остановок для блока надзора до первого тика сторожа (без записи)."""
    items = []
    seen = set()
    cards = list((detail or {}).get("tree") or []) + list((detail or {}).get("subtasks") or [])
    for node in cards:
        if not isinstance(node, dict):
            continue
        cid = str(node.get("id") or node.get("card_id") or "")
        if not cid or cid in seen:
            continue
        status = str(node.get("status") or "").strip().lower()
        if status in CLOSED_STATUSES or status in ("running", "claimed", "todo", "ready"):
            continue
        if status not in ("blocked", "scheduled", "failed", "crashed", "timed_out", "rate_limited"):
            continue
        if node.get("supervision_closed") or node.get("hold"):
            continue
        seen.add(cid)
        diag = node.get("executor_not_starting") if isinstance(node.get("executor_not_starting"), dict) else None
        if not diag:
            try:
                diag = health.classify_cause(
                    cfg, str(node.get("assignee") or ""), {"status": status},
                    list(node.get("runs") or []),
                    status=status, block_kind=str(node.get("block_kind") or ""),
                    readiness=node.get("readiness") if isinstance(node.get("readiness"), dict) else None,
                    log_info={})
            except Exception:                   # noqa: BLE001
                diag = {"cause": health.CAUSE_UNKNOWN, "reason": health.UNKNOWN_REASON}
        cause = str(diag.get("cause") or health.CAUSE_UNKNOWN)
        reason = str(diag.get("reason") or health.cause_label(cause))
        items.append({
            "card_id": cid, "title": _short(node.get("title") or cid, 120),
            "assignee": str(node.get("assignee") or ""), "kind": "blocked" if status in (
                "blocked", "scheduled") else "failed",
            "cause": cause, "cause_label": health.cause_label(cause),
            "reason": reason, "source": "наблюдение", "line": "", "port": "",
            "status": status, "safe": bool(diag.get("safe")), "at": int(now),
            "action": "wait", "action_label": "наблюдает",
            "result": "", "waiting": "ждёт решения человека" if cause == health.CAUSE_NEEDS_HUMAN
            else "нужен разбор руководителя", "attempts": 0, "card": "", "root_id": str(rid),
        })
    return items


def attach(cfg, room, rid, detail, now=None) -> dict:
    """Наложить надзор на деталь задачи (вызывается из `_stale_view` до `stale.decorate`).

    Ставит ``detail["supervision"]`` (бейдж «надзор работает/выключен», что
    заметил / что сделал / результат / что ждёт), закрывает служебные пункты
    (помечает узлы ``supervision_closed``, убирает их из ожидающих, отдаёт в
    ``supervision.closed`` с кнопкой «Вернуть») и добавляет события надзора в
    хронологию. Ничего не пишет на диск.
    """
    if not isinstance(detail, dict):
        return {}
    now = int(time.time() if now is None else now)
    rid = str(rid or detail.get("id") or "")
    room = room if isinstance(room, dict) else {"id": _room_id(room)}
    conf = settings(room)
    status = str(detail.get("status") or "")
    accepted = bool(detail.get("accepted"))
    archived = bool(detail.get("archived")) or status == "archived"
    column = str(detail.get("board_column") or detail.get("board_stage") or "")
    if not column:
        column = _column_for(cfg, room, rid, detail, status)
    frozen = column in FROZEN_COLUMNS or archived or accepted
    state = load_state(cfg, room)
    node_state = (state.get("roots") or {}).get(rid)
    node_state = node_state if isinstance(node_state, dict) else {}
    active = bool(conf.get("enabled") and not frozen)
    if not conf.get("enabled"):
        text = "Надзор выключен в настройках комнаты."
        badge = "надзор выключен"
    elif frozen:
        text = "Задача в «На проверке/Готово/Архиве» — надзор не работает."
        badge = "надзор выключен"
    else:
        text = ""
        badge = "надзор работает"
    # Проверка «всё выполнено» (даже если колонка ещё рабочая): молчим.
    if active:
        nodes = [n for n in detail.get("tree") or [] if isinstance(n, dict) and n.get("id")]
        open_nodes = [n for n in nodes if str(n.get("status") or "").lower() not in CLOSED_STATUSES]
        open_items = bool(detail.get("open_questions") or detail.get("decisions") or detail.get("next_steps"))
        if not open_nodes and not open_items:
            active = False
            badge = "надзор выключен"
            text = "Все карточки задачи выполнены — надзор выключен."
    closed = _closed_entries(cfg, room, rid, detail, node_state, now) if active else []
    closed_keys = {str(entry.get("key") or "") for entry in closed}
    closed_cards = {str(e.get("id")) for e in closed if e.get("kind") == "card"}
    closed_questions = {str(e.get("id")) for e in closed if e.get("kind") == "question"}

    def mark_node(node):
        if not isinstance(node, dict):
            return
        cid = str(node.get("id") or node.get("card_id") or "")
        if not cid or cid not in closed_cards:
            return
        entry = next((e for e in closed if e.get("kind") == "card" and str(e.get("id")) == cid), {})
        node["supervision_closed"] = True
        node["needs_you"] = False
        node["actions"] = [dict(RESTORE_ACTION)]
        node["supervision_reason"] = str(entry.get("label") or CLOSED_LABEL % "служебное")
        node["closed_reason"] = "supervision"
        node["closed_reason_label"] = node["supervision_reason"]

    for node in detail.get("tree") or []:
        mark_node(node)
    for sub in detail.get("subtasks") or []:
        mark_node(sub)
    for key in ("blocked_waiting",):
        rows = detail.get(key)
        if isinstance(rows, list):
            kept = []
            for row in rows:
                if isinstance(row, dict) and str(row.get("card_id") or row.get("id") or "") in closed_cards:
                    continue
                kept.append(row)
            detail[key] = kept
    for key in ("open_questions", "questions", "questions_open"):
        rows = detail.get(key)
        if not isinstance(rows, list):
            continue
        kept = []
        removed = 0
        for item in rows:
            if isinstance(item, dict) and str(item.get("id") or "") in closed_questions:
                item["supervision_closed"] = True
                item["gate_hidden"] = True
                item["needs_you"] = False
                item["needs_answer"] = False
                item["state"] = "dismissed"
                item["answer_state"] = "dismissed"
                item["closed_reason"] = "supervision"
                entry = next((e for e in closed if e.get("kind") == "question"
                              and str(e.get("id")) == str(item.get("id"))), {})
                item["closed_reason_label"] = str(entry.get("label") or CLOSED_LABEL % "служебное")
                item["actions"] = [dict(RESTORE_ACTION)]
                removed += 1
                continue
            kept.append(item)
        detail[key] = kept
        if removed and key in ("open_questions", "questions_open"):
            summary = detail.get("questions_summary")
            if isinstance(summary, dict) and summary.get("open") is not None:
                summary["open"] = max(0, _int(summary.get("open"), 0) - removed)
    summary = node_state.get("summary") if isinstance(node_state.get("summary"), dict) else {}
    items = list(node_state.get("items") or []) if active else []
    if active and not items:
        items = _live_items(cfg, room, rid, detail, now)
    if active and not summary and items:
        summary = {"at": now, "noticed": len(items), "did": 0, "result": "",
                   "waiting": _short("; ".join(str(it.get("waiting") or "") for it in items), 300)}
    events = list((state.get("events") or {}).get(rid) or []) if active else []
    timeline = detail.get("timeline")
    if isinstance(timeline, list) and events:
        existing = {(str(e.get("kind") or ""), _int(e.get("at"), 0), str(e.get("text") or ""))
                    for e in timeline if isinstance(e, dict)}
        added = False
        for event in events:
            mark = ("supervision", _int(event.get("at"), 0), str(event.get("text") or ""))
            if mark in existing:
                continue
            timeline.append({"at": mark[1], "kind": "supervision",
                             "task_id": str(event.get("task_id") or rid),
                             "actor": "supervision", "text": str(event.get("text") or "")})
            added = True
        if added:
            timeline.sort(key=lambda e: (_int((e or {}).get("at"), 0) if isinstance(e, dict) else 0))
    payload = {
        "enabled": bool(conf.get("enabled")),
        "active": bool(active),
        "status": "working" if active else "off",
        "badge": badge,
        "badge_tone": "ok" if active else "muted",
        "self_heal": bool(conf.get("self_heal")),
        "text": text,
        "items": items if active else [],
        "closed": closed,
        "closed_count": len(closed),
        "last": {"at": _int(summary.get("at"), 0),
                 "noticed": _int(summary.get("noticed"), 0),
                 "did": _int(summary.get("did"), 0),
                 "result": str(summary.get("result") or ""),
                 "waiting": str(summary.get("waiting") or "")},
        "summary": {"noticed": _int(summary.get("noticed"), 0),
                    "did": _int(summary.get("did"), 0),
                    "result": str(summary.get("result") or ""),
                    "waiting": str(summary.get("waiting") or "")},
        "column": column,
        "loss_check": dict(state.get("loss_check") or {}),
        "stale_after_s": int(conf.get("stale_s") or 900),
        "take_timeout_s": int(conf.get("take_timeout_s") or 600),
        "empty_wait_s": int(conf.get("empty_wait_s") or 900),
        "now": now,
    }
    detail["supervision"] = payload
    return payload


# ---------------------------------------------------------------- «Вернуть» ---

def restore(cfg, room, rid, body) -> dict:
    """Действие ``supervision_restore``: вернуть пункт, закрытый надзором.

    Пометка снимается в состоянии комнаты (``restored``), чтобы служебная
    эвристика не закрыла пункт снова; в доску ничего не пишется.
    """
    room = room if isinstance(room, dict) else {"id": str(room or "")}
    rid = str(rid or "")
    body = body if isinstance(body, dict) else {}
    kind = str(body.get("kind") or "").strip().lower()
    ident = str(body.get("id") or body.get("card_id") or "").strip()
    if not kind or not ident:
        target = body.get("target") if isinstance(body.get("target"), dict) else {}
        kind = kind or str(target.get("kind") or "").strip().lower()
        ident = ident or str(target.get("id") or "").strip()
    if not kind or not ident or kind not in ("card", "question"):
        raise SupervisionError("bad_request", "Нужны kind (card|question) и id пункта.")
    now = int(time.time())
    state = load_state(cfg, room)
    node_state = _node_state(state, rid)
    key = "%s:%s" % (kind, ident)
    dismissed = node_state.setdefault("dismissed", {})
    entry = dismissed.pop(key, None)
    node_state.setdefault("restored", {})[key] = now
    save_state(cfg, room, state)
    _journal(cfg, _room_id(room),
             "Возвращено из закрытых надзором: %s." % _short((entry or {}).get("text") or ident, 120),
             root_id=rid)
    return {"ok": True, "action": "supervision_restore", "restored": True,
            "kind": kind, "id": ident, "key": key,
            "message": "Пункт возвращён — надзор больше его не закрывает."}


# ------------------------------------------------------------------ чтение ---

def state_view(cfg, room, rid=None) -> dict:
    """Read-only снимок для диагностики: правила, последние действия, копии навыков."""
    room = room if isinstance(room, dict) else {"id": str(room or "")}
    conf = settings(room)
    state = load_state(cfg, room)
    roots = state.get("roots") or {}
    if rid:
        roots = {str(rid): roots.get(str(rid)) or {}}
    return {"room": _room_id(room), "settings": conf,
            "roots": roots, "heals": list(state.get("heals") or [])[-30:],
            "loss_check": dict(state.get("loss_check") or {}),
            "updated_at": int(state.get("updated_at") or 0),
            "rules": {"self_heal_default": True, "card_gap_s": conf["card_gap_s"],
                      "max_attempts": conf["max_attempts"],
                      "frozen_columns": list(FROZEN_COLUMNS),
                      "closed_label": CLOSED_LABEL % "…"}}


__all__ = ["TICK_S", "STATE_FILE", "FROZEN_COLUMNS", "CLOSED_STATUSES", "CARD_TITLE_PREFIX",
           "CARD_MARK", "CLOSED_LABEL", "RESTORE_ACTION", "DEFAULTS", "SERVICE_RE",
           "SupervisionError", "settings", "state_path", "load_state", "save_state",
           "is_service_text", "bundled_skill_dir", "heal_missing_skill", "tick", "attach",
           "restore", "state_view"]
