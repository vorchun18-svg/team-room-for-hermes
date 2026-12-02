"""Расход задачи и «не на ту модель» — ЕДИНЫЙ источник правды (K1 волны 34, Д83 а–г).

Зачем модуль: до волны 34 одно и то же число считалось в четырёх местах и по-разному —
`usage.py` («модель не как у первой сессии» + любые события `reclaimed`/`model_override_set`),
`limits.py` («зря» по метке `!` у сессий), `model_guard.wrong_model_spend` (по ожидаемой
модели, но сравнение по буквам) и `agent_models.sent_of` (`mismatch` по буквам). В
интерфейсе из этого получалось «N карточек не на ту модель, токены ушли дважды», хотя
проверка по факту давала 0. Здесь один расчёт и один словарь (контракт K1):

    usage       — вызовы/токены/деньги по моделям, итог и по карточкам (топ-10);
    wrong_model — карточки с вердиктом `wrong` (реально чужая модель), `label_only`
                  (та же модель иначе записана — в счётчик НЕ входит) и `restart_waste`
                  (карточку перезапускали — токены ушли дважды). `wrong_model.count`
                  считает карточки с вердиктом ≠ `label_only` (так требует K1 и мок E:
                  перезапуски не скрываются), а `wrong`/`restarts` дают раскладку.

Производительность (волна 34, доводчик):
* сессии читаются ПАЧКОЙ: один `state.db` на профиль и один `task_runs` на задачу,
  а не по соединению на сессию;
* готовый ответ задачи держится по ОТПЕЧАТКУ (файлы доски и `state.db`), а не только
  по TTL: опрос раз в 5 с не пересчитывает то, что не менялось;
* `/api/health` НЕ считает в запросе: готовое число лежит в снимке
  `<данные>/state/wrong_model_health.json`, обновляет его фоновый поток; на холодном
  старте health сразу отдаёт «считается…», а не ждёт `state.db` (замер до правки:
  27,10 с под занятой доской, 2,3 с на копии живых данных).

Сравнение имён — только через `agent_models.model_key` (там же сборка/префикс провайдера).
Чтение: `state.db` профилей и доска — `mode=ro`, ничего не пишем и агентов не запускаем.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path

try:                                        # import server.thread_usage
    from . import agent_models as models
    from . import model_guard as guard
except ImportError:                          # python server/app.py (плоский импорт)
    import agent_models as models            # type: ignore
    import model_guard as guard              # type: ignore

#: потолок карточек за один расчёт (одна большая задача — ~300 карточек)
MAX_CARDS = 400
#: сколько секунд держим готовый ответ без проверки отпечатка (страница задачи)
CACHE_TTL = 30
#: дольше этого готовый ответ не живёт даже при неизменных файлах
CACHE_MAX_AGE = 1800
#: свежесть снимка для health (сторож обновляет его в фоне)
HEALTH_TTL = 15
#: сколько health ждёт первый расчёт на холодном старте (дальше — «считается…»)
HEALTH_WAIT = 0.35
_CACHE: dict = {}
#: снимок health: ключ (каталог данных, комнаты) → {"at": float, "data": dict}
_HEALTH: dict = {}
_HEALTH_LOCK = threading.Lock()
_REFRESHING: dict = {}
#: вердикты K1
VERDICTS = ("wrong", "label_only", "restart_waste")
#: человеческая причина по вердикту (готовая подпись, интерфейс её только показывает)
_REASON = {"wrong": "работа шла на другой модели, чем выбрана в комнате",
           "label_only": "та же модель записана иначе (номер сборки/префикс провайдера)",
           "restart_waste": "карточку запускали повторно — токены ушли дважды"}
#: какие вердикты входят в главный счётчик (K1: только `label_only` не входит)
_COUNTED = ("wrong", "restart_waste")


_TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
_SPEND_COLUMNS = ("model", "billing_provider", "estimated_cost_usd", "api_call_count",
                  "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


def _empty() -> dict:
    return {"by_model": [], "total": {"calls": 0, "input_tokens": 0, "output_tokens": 0,
                                      "cache_read_tokens": 0, "cache_write_tokens": 0,
                                      "cost_usd": 0.0},
            "by_card": []}


def _tokens(spend: dict) -> dict:
    """Токены сессии по видам (для раскладки по моделям и карточкам)."""
    return {k: int(spend.get(k) or 0) for k in _TOKENS}


def _empty_wrong() -> dict:
    return {"count": 0, "tokens": 0, "cost_usd": 0.0,
            "text": "Ошибочных запусков не было", "wrong": 0, "restarts": 0,
            "restart_cards": 0, "label_only": 0, "restarts_tokens": 0,
            "by_verdict": {"wrong": 0, "label_only": 0, "restart_waste": 0},
            "items": []}


def _data_dir(cfg) -> str:
    return str(getattr(cfg, "data_dir", "") or "")


def _board_of(cfg, room) -> str:
    return str((room or {}).get("board") or getattr(cfg, "board", "") or "team")


# ---------------------------------------------------------------- чтение сессий

def _titles(con, ids) -> dict:
    """Названия и время старта карточек одним чтением (для списка «не на ту модель»)."""
    ids = [str(i) for i in ids or [] if i][:MAX_CARDS]
    if not ids:
        return {}
    marks = ", ".join("?" * len(ids))
    try:
        rows = con.execute("SELECT id, title, started_at FROM tasks WHERE id IN (%s)"
                           % marks, ids).fetchall()
        return {str(r["id"]): {"title": str(r["title"] or ""),
                               "at": int(r["started_at"] or 0)} for r in rows}
    except Exception:                        # noqa: BLE001 - старой схемы может не быть
        try:
            rows = con.execute("SELECT id, title FROM tasks WHERE id IN (%s)" % marks,
                               ids).fetchall()
            return {str(r["id"]): {"title": str(r["title"] or ""), "at": 0} for r in rows}
        except Exception:                    # noqa: BLE001 - доска нечитаема
            return {}


def _runs_map(con, ids) -> dict:
    """Все прогоны карточек ОДНИМ чтением: id карточки → [строки task_runs]."""
    out: dict = {}
    ids = [str(i) for i in ids or [] if i][:MAX_CARDS]
    if not ids:
        return out
    try:
        columns = guard._columns(con, "task_runs")     # noqa: SLF001 - общий разбор схемы
        if not columns:
            return out
        wanted = [c for c in ("id", "task_id", "profile", "metadata", "outcome",
                              "status", "started_at") if c in columns]
        if not {"id", "task_id"}.issubset(wanted):
            return out
        # SQLite: не больше 900 связанных параметров на запрос — режем по 200 карточек.
        for start in range(0, len(ids), 200):
            chunk = ids[start:start + 200]
            marks = ",".join("?" * len(chunk))
            rows = con.execute("SELECT %s FROM task_runs WHERE task_id IN (%s) ORDER BY id"
                               % (", ".join(wanted), marks), chunk).fetchall()
            for row in rows:
                out.setdefault(str(row["task_id"]), []).append(row)
    except Exception:                        # noqa: BLE001 - старая схема без task_runs
        return {}
    return out


def _event_sessions(con, runs_by_card) -> dict:
    """`run_id -> session_id` из событий `owner_admitted` (для прогонов без metadata).

    Убитые сторожем прогоны (`reclaimed`) не пишут id сессии в `task_runs.metadata` —
    там только pid. Без этого падения 953 прогона `t_cf08e0ca` были невидимы, и
    «не на ту модель» показывал 0. Читаем пачкой, по 400 run_id на запрос.
    """
    ids = []
    for runs in (runs_by_card or {}).values():
        for run in runs or []:
            try:
                rid = int(run["id"])
            except (KeyError, IndexError, TypeError, ValueError):
                continue
            ids.append(rid)
    out: dict = {}
    if not ids:
        return out
    for start in range(0, len(ids), 400):
        chunk = ids[start:start + 400]
        marks = ",".join("?" * len(chunk))
        try:
            rows = con.execute("SELECT run_id, payload FROM task_events "
                               "WHERE kind='owner_admitted' AND run_id IN (%s) "
                               "ORDER BY id" % marks, chunk).fetchall()
        except Exception:                    # noqa: BLE001 - старая схема без run_id
            return out
        for row in rows:
            try:
                payload = json.loads(row["payload"] or "{}")
            except (TypeError, ValueError):
                continue
            sid = str((payload or {}).get("session_id") or "").strip()
            if sid:
                out[int(row["run_id"])] = sid
    return out


def _session_spend_bulk(cfg, pairs) -> dict:
    """Токены/деньги сессий пачкой: один `state.db` на профиль, один SELECT на файл.

    ``pairs`` — [(профиль, id сессии)]. Возвращает {(путь state.db, id): словарь}.
    Раньше на каждую сессию открывалось соединение с `state.db` (до 451 МБ), и большая
    задача с сотнями прогонов занимала десятки секунд. Здесь одно соединение на файл.
    """
    wanted: dict = {}
    for profile, sid in pairs or []:
        sid = str(sid or "").strip()
        if not sid:
            continue
        try:
            path = str(models.state_path(cfg, profile))
        except Exception:                    # noqa: BLE001 - профиль без пути
            continue
        wanted.setdefault(path, set()).add(sid)
    out: dict = {}
    for path, sids in wanted.items():
        try:
            if not Path(path).exists():
                continue
            con = sqlite3.connect("file:%s?mode=ro" % Path(path).as_posix(), uri=True,
                                  timeout=5)
        except Exception:                    # noqa: BLE001 - файла нет/занят
            continue
        try:
            con.row_factory = sqlite3.Row
            columns = guard._columns(con, "sessions")   # noqa: SLF001 - общий разбор схемы
            if not columns:
                continue
            wanted_cols = [c for c in _SPEND_COLUMNS if c in columns]
            if not wanted_cols:
                continue
            ids = sorted(sids)
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                marks = ",".join("?" * len(chunk))
                rows = con.execute("SELECT id, %s FROM sessions WHERE id IN (%s)"
                                   % (", ".join(wanted_cols), marks), chunk).fetchall()
                for row in rows:
                    data = dict(row)
                    spend = {"model": str(data.get("model") or "").strip(),
                             "provider": str(data.get("billing_provider") or "").strip(),
                             "cost_usd": None, "calls": 0, "input_tokens": 0,
                             "output_tokens": 0, "cache_read_tokens": 0,
                             "cache_write_tokens": 0}
                    for name in ("calls", "input_tokens", "output_tokens",
                                 "cache_read_tokens", "cache_write_tokens"):
                        column = {"calls": "api_call_count"}.get(name, name)
                        try:
                            spend[name] = int(data.get(column) or 0)
                        except (TypeError, ValueError):
                            spend[name] = 0
                    if data.get("estimated_cost_usd") not in (None, ""):
                        try:
                            spend["cost_usd"] = round(float(data["estimated_cost_usd"]), 4)
                        except (TypeError, ValueError):
                            spend["cost_usd"] = None
                    out[(path, str(row["id"]))] = spend
        except Exception:                    # noqa: BLE001 - нет файла/схемы: пусто
            continue
        finally:
            try:
                con.close()
            except Exception:                # noqa: BLE001
                pass
    return out


def _run_field(run, name: str, default=""):
    """Поле строки `task_runs` без падения на старой схеме (нет колонки — значение по умолчанию)."""
    try:
        return run[name] if name in run.keys() else default
    except (KeyError, IndexError):
        return default


def _expected_for(cfg, room, card, profile, chosen) -> dict:
    """Ожидаемая модель для КОНКРЕТНОГО прогона карточки (W34-F1, C-02).

    Порядок:
      1. выбор человека для карточки (`user_model`, действие «сменить модель»);
      2. `model_override` карточки — но только для её ТЕКУЩЕГО исполнителя и только
         если он не противоречит выбору комнаты для этого исполнителя; «застрявшее»
         переопределение (модель юриста на карточке критика) — это и есть дефект,
         ожиданием оно не становится;
      3. выбор комнаты для профиля ЭТОГО прогона (юрист/критик в разных раундах);
      4. модель профиля из `config.yaml` (только чтение).
    """
    out = {"provider": "", "model": "", "reasoning": "", "source": "none"}
    cid = str((card or {}).get("id") or "")
    chosen = chosen if isinstance(chosen, dict) else {}
    if chosen.get("model"):
        out.update(provider=str(chosen.get("provider") or ""),
                   model=str(chosen.get("model") or ""), source="user")
        return out
    settings = models.settings_of(room).get(str(profile or "")) or {}
    room_model = str(settings.get("model") or "")
    room_provider = str(settings.get("provider") or "")
    override = str((card or {}).get("model") or "")
    override_provider = str((card or {}).get("provider") or "")
    same_assignee = str((card or {}).get("assignee") or "") == str(profile or "")
    if override and same_assignee:
        if not room_model or models.model_key(override) == models.model_key(room_model):
            out.update(provider=override_provider, model=override,
                       reasoning=str((card or {}).get("reasoning") or ""), source="card")
            return out
        out["stale_override"] = {"provider": override_provider, "model": override}
    if room_model:
        out.update(provider=room_provider, model=room_model,
                   reasoning=str(settings.get("reasoning") or ""), source="room")
        return out
    try:
        info = models.default_info(cfg, str(profile or "")) or {}
    except Exception:                        # noqa: BLE001 - конфиг вторичен
        info = {}
    if info.get("model"):
        out.update(provider=str(info.get("provider") or ""), model=str(info.get("model") or ""),
                   reasoning=str(info.get("reasoning") or ""), source="profile")
    return out


def _rows(cfg, room, ids) -> list:
    """Фактические сессии карточек: по одной записи на сессию, новые первыми."""
    board = _board_of(cfg, room)
    try:
        cards = models.card_map(cfg, room, board=board)
    except Exception:                        # noqa: BLE001 - доска вторична
        cards = {}
    con = guard._connect(cfg, board)         # один общий разъём (mode=ro)
    if con is None:
        return []
    try:
        titles = _titles(con, ids)
        runs_by_card = _runs_map(con, ids)
        event_sessions = _event_sessions(con, runs_by_card)
    finally:
        con.close()
    try:
        chosen_all = guard.user_models(cfg, str((room or {}).get("id") or ""))
    except Exception:                        # noqa: BLE001 - выбор человека вторичен
        chosen_all = {}
    wanted: list = []
    for cid in [str(i) for i in ids or [] if i][:MAX_CARDS]:
        card = cards.get(cid) or {}
        profile = str(card.get("assignee") or "")
        if not profile:
            continue
        for run in runs_by_card.get(cid) or []:
            sid = models._session_id(_run_field(run, "metadata"))  # noqa: SLF001
            if not sid:
                try:
                    sid = event_sessions.get(int(run["id"])) or ""
                except (KeyError, TypeError, ValueError):
                    sid = ""
            if not sid:
                continue
            wanted.append((str(_run_field(run, "profile") or profile), str(sid)))
    spends = _session_spend_bulk(cfg, wanted)
    out: list = []
    expected_cache: dict = {}
    for cid in [str(i) for i in ids or [] if i][:MAX_CARDS]:
        card = cards.get(cid) or {}
        profile = str(card.get("assignee") or "")
        if not profile:
            continue
        for run in runs_by_card.get(cid) or []:
            sid = models._session_id(_run_field(run, "metadata"))  # noqa: SLF001
            if not sid:
                try:
                    sid = event_sessions.get(int(run["id"])) or ""
                except (KeyError, TypeError, ValueError):
                    sid = ""
            if not sid:
                continue
            use_profile = str(_run_field(run, "profile") or profile)
            try:
                path = str(models.state_path(cfg, use_profile))
            except Exception:                # noqa: BLE001
                continue
            spend = spends.get((path, str(sid))) or {}
            if not spend.get("model"):
                continue
            key = (cid, use_profile, profile)
            if key not in expected_cache:
                expected_cache[key] = _expected_for(cfg, room, card, use_profile,
                                                    chosen_all.get(cid) or {})
            out.append({"card_id": cid,
                        "title": (titles.get(cid) or {}).get("title", ""),
                        "profile": use_profile, "session_id": str(sid),
                        "run_id": _run_field(run, "id", None),
                        "run_outcome": str(_run_field(run, "outcome") or ""),
                        "run_status": str(_run_field(run, "status") or ""),
                        "run_started_at": int(_run_field(run, "started_at", 0) or 0),
                        "at": int((titles.get(cid) or {}).get("at") or 0),
                        "model": str(spend.get("model") or ""),
                        "provider": str(spend.get("provider") or ""),
                        "calls": int(spend.get("calls") or 0),
                        "tokens": _tokens(spend),
                        "cost_usd": spend.get("cost_usd"),
                        "expected": expected_cache[key]})
    return out


# ---------------------------------------------------------------- отпечаток кэша

def _stat_sig(path) -> tuple | None:
    try:
        st = os.stat(str(path))
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return None


def _signal_tuple(cfg, room, profiles) -> tuple:
    """Дешёвый отпечаток данных: доска (+ WAL) и `state.db` участников (+ WAL)."""
    parts: list = []
    try:
        db = str(cfg.kanban_db(_board_of(cfg, room)))
        parts = [("board", _stat_sig(db)), ("board-wal", _stat_sig(db + "-wal"))]
    except Exception:                        # noqa: BLE001 - пути нет
        parts = []
    try:
        room_id = str((room or {}).get("id") or "")
        if room_id:
            parts.append(("guard", _stat_sig(guard.state_path(cfg, room_id))))
    except Exception:                        # noqa: BLE001 - состояния может не быть
        pass
    try:
        parts.append(("rooms", _stat_sig(Path(_data_dir(cfg)) / "rooms.json")))
    except Exception:                        # noqa: BLE001 - реестра может не быть
        pass
    for profile in sorted({str(p) for p in profiles if p}):
        try:
            path = str(models.state_path(cfg, profile))
        except Exception:                    # noqa: BLE001
            continue
        parts.append((profile, _stat_sig(path), _stat_sig(path + "-wal")))
    return tuple(parts)


def _cache_entry_ok(cfg, room, entry) -> bool:
    """Готовый ответ годен, пока не изменились файлы доски/`state.db` (отпечаток)."""
    age = time.time() - float(entry.get("at") or 0)
    if age > CACHE_MAX_AGE:
        return False
    profiles = entry.get("profiles") or []
    if not profiles:
        return age < CACHE_TTL          # нечего сверять — короткий TTL, не вечный кэш
    try:
        return _signal_tuple(cfg, room, profiles) == entry.get("signals")
    except Exception:                    # noqa: BLE001 - отпечаток не должен ронять страницу
        return age < CACHE_TTL


def reset_cache() -> None:
    """Сбросить кэши (тесты и смена данных в одном процессе)."""
    _CACHE.clear()
    with _HEALTH_LOCK:
        _HEALTH.clear()


# ---------------------------------------------------------------- расчёт K1

def _abnormal_run(row) -> bool:
    """Прогон закончился аварийно (снят/ошибка), а не нормальной передачей работы."""
    outcome = str((row or {}).get("run_outcome") or "").lower()
    status = str((row or {}).get("run_status") or "").lower()
    return outcome in ("reclaimed", "error", "failed", "cancelled", "canceled", "lost",
                       "timeout", "crashed", "aborted") or \
        status in ("reclaimed", "error", "failed", "cancelled", "canceled", "lost",
                   "timeout", "crashed", "aborted")


def summarize(cfg, room, ids, *, fresh: bool = False) -> dict:
    """``{usage, wrong_model}`` по карточкам (K1). Пустые ids — пустой расчёт.

    ``fresh=True`` — не брать готовый ответ (денежные отчёты и аудит всегда считают
    заново); страница задачи и опрос health пользуются кэшем по отпечатку.
    """
    ids = [str(i) for i in (ids or []) if i]
    room = room if isinstance(room, dict) else {}
    room_id = str(room.get("id") or "")
    if not ids or not room_id or getattr(cfg, "mock", False) or getattr(cfg, "demo", False):
        return {"usage": _empty(), "wrong_model": _empty_wrong()}
    key = (_data_dir(cfg), room_id, tuple(ids))
    now = time.time()
    hit = _CACHE.get(key)
    if hit and not fresh and _cache_entry_ok(cfg, room, hit):
        return hit["data"]
    rows = _rows(cfg, room, ids)
    usage = _empty()
    by_model: dict = {}
    by_card: dict = {}
    items: list = []
    for row in rows:
        model = row["model"]
        spend_tokens = row["tokens"]
        token_total = sum(spend_tokens.values())
        slot = by_model.setdefault(model, {"provider": row["provider"], "model": model,
                                           "label": guard.short(row["provider"], model),
                                           "calls": 0, "input_tokens": 0, "output_tokens": 0,
                                           "cache_read_tokens": 0, "cache_write_tokens": 0,
                                           "cost_usd": 0.0, "share": 0.0})
        slot["calls"] += row["calls"]
        slot["cost_usd"] = round(slot["cost_usd"] + float(row["cost_usd"] or 0), 6)
        for name in _TOKENS:
            slot[name] += spend_tokens[name]
        usage["total"]["calls"] += row["calls"]
        usage["total"]["cost_usd"] = round(usage["total"]["cost_usd"]
                                           + float(row["cost_usd"] or 0), 6)
        for name in _TOKENS:
            usage["total"][name] += spend_tokens[name]
        card = by_card.setdefault(row["card_id"], {"card_id": row["card_id"],
                                                   "title": row["title"], "profile": row["profile"],
                                                   "model": model, "calls": 0, "tokens": 0,
                                                   "cost_usd": 0.0})
        card["calls"] += row["calls"]
        card["tokens"] += token_total
        card["cost_usd"] = round(card["cost_usd"] + float(row["cost_usd"] or 0), 6)
        if row["model"] and card["model"] != row["model"]:
            card["model"] = row["model"]
        expected = row["expected"] or {}
        exp_model = str(expected.get("model") or "")
        verdict = "same"
        if exp_model:
            verdict = models.model_key_diff(exp_model, model)
        # Повторный прогон = токены ушли дважды, если САМ прогон закончился аварийно
        # (снят сторожем/ошибка) и модель была верной: работа не доведена до конца,
        # токены потрачены, карточку запускали снова. Обычные раунды
        # «юрист → критик → юрист» и успешное восстановление после снятия — не
        # расточительство (раньше они ложно давали 45 761 491 токен на `t_cf08e0ca`).
        if verdict == "same" and _abnormal_run(row):
            verdict = "restart_waste"
        if verdict in VERDICTS:
            items.append({"card_id": row["card_id"], "title": row["title"],
                          "profile": row["profile"], "session_id": row["session_id"],
                          "expected": {"provider": str(expected.get("provider") or ""),
                                       "model": exp_model,
                                       "reasoning": str(expected.get("reasoning") or "")},
                          "actual": {"provider": row["provider"], "model": model},
                          "calls": row["calls"], "tokens": token_total,
                          "input_tokens": spend_tokens["input_tokens"],
                          "output_tokens": spend_tokens["output_tokens"],
                          "cache_read_tokens": spend_tokens["cache_read_tokens"],
                          "cache_write_tokens": spend_tokens["cache_write_tokens"],
                          "cost_usd": row["cost_usd"], "at": row["at"],
                          "verdict": verdict, "reason": _REASON[verdict]})
    total_tokens = sum(sum(int(m[k]) for k in _TOKENS) for m in by_model.values()) or 1
    for slot in by_model.values():
        tokens = int(slot["input_tokens"] + slot["output_tokens"] + slot["cache_read_tokens"]
                     + slot["cache_write_tokens"])
        slot["share"] = round(tokens / float(total_tokens), 4)
    usage["by_model"] = sorted(by_model.values(), key=lambda m: (-m["cost_usd"], -m["calls"]))
    usage["by_card"] = sorted(by_card.values(), key=lambda c: -c["cost_usd"])[:10]
    # K1: в счётчик входят все вердикты, кроме `label_only` (перезапуски НЕ скрываем),
    # но раскладку отдаём отдельно: wrong — реально чужая модель, restarts — повторы.
    counted = [i for i in items if i["verdict"] in _COUNTED]
    wrong = [i for i in items if i["verdict"] == "wrong"]
    restarts = [i for i in items if i["verdict"] == "restart_waste"]
    labels = [i for i in items if i["verdict"] == "label_only"]
    counted_cards = {i["card_id"] for i in counted}
    wrong_cards = {i["card_id"] for i in wrong}
    restart_cards = {i["card_id"] for i in restarts}
    counted_tokens = sum(i["tokens"] for i in counted)
    counted_cost = round(sum(float(i["cost_usd"] or 0) for i in counted), 6)
    result = {"usage": usage,
              "wrong_model": {
                  "count": len(counted_cards), "tokens": counted_tokens,
                  "cost_usd": counted_cost,
                  "text": _text(len(counted_cards), counted_tokens, counted_cost,
                                wrong=len(wrong_cards), restarts=len(restarts)),
                  "wrong": len(wrong_cards), "restarts": len(restarts),
                  "restart_cards": len(restart_cards),
                  "label_only": len({i["card_id"] for i in labels}),
                  "restarts_tokens": sum(i["tokens"] for i in restarts),
                  "by_verdict": {"wrong": len(wrong), "label_only": len(labels),
                                 "restart_waste": len(restarts)},
                  "items": items}}
    _CACHE[key] = {"at": now, "data": result, "profiles": sorted({r["profile"] for r in rows}),
                   "signals": _signal_tuple(cfg, room, {r["profile"] for r in rows})}
    if len(_CACHE) > 200:
        # вытесняем самый старый, а не весь кэш: иначе опрос теряет всё разом
        for old in sorted(list(_CACHE), key=lambda k: _CACHE.get(k, {}).get("at") or 0)[:50]:
            _CACHE.pop(old, None)
    return result


def wrong_text(cards: int, tokens: int, cost: float, *, wrong=None, restarts=None) -> str:
    """Публичное имя готовой строки (её показывают деталь, health и лимиты)."""
    return _text(cards, tokens, cost, wrong=wrong, restarts=restarts)


def _text(cards: int, tokens: int, cost: float, *, wrong=None, restarts=None) -> str:
    """Готовая строка «Карточек с потерянным расходом: N (не на той модели: W…)»."""
    if not cards:
        return "Ошибочных запусков не было"
    text = "Карточек с потерянным расходом: %d" % int(cards)
    parts = []
    if wrong is not None:
        parts.append("не на той модели: %d" % int(wrong))
    if restarts:
        parts.append("повторных запусков: %d" % int(restarts))
    if parts:
        text += " (" + ", ".join(parts) + ")"
    text += ", потеряно %s %s" % ("{:,}".format(int(tokens)).replace(",", " "),
                                  guard.models_ru(int(tokens), "токен", "токена", "токенов"))
    if cost > 0:
        text += ", ≈ $%.2f" % cost
    return text


# ---------------------------------------------------------------- снимок для health

def _health_file(cfg) -> Path:
    base = Path(getattr(cfg, "state_dir", "") or (Path(_data_dir(cfg)) / "state"))
    return base / "wrong_model_health.json"


def _health_key(cfg, rooms) -> tuple:
    return (_data_dir(cfg), tuple(str(r.get("id") or "") for r in rooms or []
                                  if isinstance(r, dict) and r.get("id")))


def _public(data: dict, *, pending=False, stale=False) -> dict:
    out = dict(data or {})
    out["by_verdict"] = dict(out.get("by_verdict") or {})
    out["rooms"] = list(out.get("by_room") or [])
    out["pending"] = bool(pending)
    out["stale"] = bool(stale)
    return out


def _compute_health(cfg, rooms) -> dict:
    """Сумма K1 по комнатам для health/«Проверок системы» (вне запроса)."""
    out = _empty_wrong()
    out.pop("items", None)
    out["by_room"] = []
    out["at"] = int(time.time())
    out["count"] = 0
    out["tokens"] = 0
    out["cost_usd"] = 0.0
    out["wrong"] = 0
    out["restarts"] = 0
    out["label_only"] = 0
    out["restarts_tokens"] = 0
    out["by_verdict"] = {"wrong": 0, "label_only": 0, "restart_waste": 0}
    if getattr(cfg, "mock", False) or getattr(cfg, "demo", False):
        out["text"] = "Ошибочных запусков не было"
        return out
    for room in rooms or []:
        if not isinstance(room, dict) or not room.get("id"):
            continue
        try:
            summary = room_summary(cfg, room).get("wrong_model") or {}
        except Exception:                    # noqa: BLE001 - одна комната не валит счётчик
            continue
        out["count"] += int(summary.get("count") or 0)
        out["tokens"] += int(summary.get("tokens") or 0)
        out["cost_usd"] = round(out["cost_usd"] + float(summary.get("cost_usd") or 0), 6)
        out["wrong"] += int(summary.get("wrong") or 0)
        out["restarts"] += int(summary.get("restarts") or 0)
        out["label_only"] += int(summary.get("label_only") or 0)
        out["restarts_tokens"] += int(summary.get("restarts_tokens") or 0)
        for name, value in (summary.get("by_verdict") or {}).items():
            out["by_verdict"][name] = out["by_verdict"].get(name, 0) + int(value or 0)
        out["by_room"].append({"id": str(room.get("id") or ""),
                               "count": int(summary.get("count") or 0),
                               "tokens": int(summary.get("tokens") or 0),
                               "cost_usd": round(float(summary.get("cost_usd") or 0), 6),
                               "wrong": int(summary.get("wrong") or 0),
                               "restarts": int(summary.get("restarts") or 0)})
    out["text"] = _text(out["count"], out["tokens"], out["cost_usd"],
                        wrong=out["wrong"], restarts=out["restarts"])
    return out


def _write_health(cfg, key, data) -> None:
    """Снимок на диск: после перезапуска health показывает прошлое число, не «0»."""
    try:
        path = _health_file(cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = dict(data)
        payload["rooms"] = [r.get("id") for r in data.get("by_room") or []]
        tmp = path.with_name("%s.%d.%d.tmp" % (path.name, os.getpid(),
                                               threading.get_ident()))
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(str(tmp), str(path))
    except Exception:                        # noqa: BLE001 - снимок вторичен
        pass


def _read_health(cfg, key) -> dict | None:
    try:
        path = _health_file(cfg)
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        if list(data.get("rooms") or []) != [r for r in key[1]]:
            return None
        data.setdefault("by_room", [])
        data.setdefault("by_verdict", {"wrong": 0, "label_only": 0, "restart_waste": 0})
        return data
    except Exception:                        # noqa: BLE001 - битый файл не валит health
        return None


def _refresh_worker(cfg, rooms, key) -> None:
    try:
        data = _compute_health(cfg, rooms)
        with _HEALTH_LOCK:
            _HEALTH[key] = {"at": time.time(), "data": data}
        _write_health(cfg, key, data)
    except Exception:                        # noqa: BLE001 - фон не роняет сервер
        pass
    finally:
        with _HEALTH_LOCK:
            _REFRESHING.pop(key, None)


def _start_refresh(cfg, rooms, key):
    with _HEALTH_LOCK:
        thread = _REFRESHING.get(key)
        if thread is not None and thread.is_alive():
            return thread
        thread = threading.Thread(target=_refresh_worker, args=(cfg, rooms, key),
                                  name="wrong-model-health", daemon=True)
        _REFRESHING[key] = thread
    thread.start()
    return thread


def health_state(cfg, rooms, *, wait: float | None = None) -> dict:
    """Готовое число для `/api/health` БЕЗ расчёта в запросе.

    1. свежий снимок (< ``HEALTH_TTL``) — сразу;
    2. старый снимок — сразу, пересчёт в фоне (`stale: true`);
    3. снимка нет — короткое ожидание ``HEALTH_WAIT`` (маленькие комнаты успевают),
       иначе `pending: true` и текст «считается…»; расчёт продолжается в фоне.
    """
    rooms = [r for r in (rooms or []) if isinstance(r, dict) and r.get("id")]
    key = _health_key(cfg, rooms)
    now = time.time()
    with _HEALTH_LOCK:
        hit = _HEALTH.get(key)
    if hit and now - float(hit.get("at") or 0) < HEALTH_TTL:
        return _public(hit["data"], pending=False, stale=False)
    if hit:
        _start_refresh(cfg, rooms, key)
        return _public(hit["data"], pending=False, stale=True)
    disk = _read_health(cfg, key)
    if disk:
        with _HEALTH_LOCK:
            _HEALTH[key] = {"at": float(disk.get("at") or 0), "data": disk}
        _start_refresh(cfg, rooms, key)
        return _public(disk, pending=False, stale=True)
    thread = _start_refresh(cfg, rooms, key)
    if thread is not None:
        thread.join(HEALTH_WAIT if wait is None else max(0.0, float(wait)))
    with _HEALTH_LOCK:
        hit = _HEALTH.get(key)
    if hit:
        return _public(hit["data"], pending=False, stale=False)
    out = _empty_wrong()
    out.pop("items", None)
    out.update({"count": 0, "tokens": 0, "cost_usd": 0.0,
                "text": "Считается…", "pending": True, "stale": False,
                "at": int(now), "by_room": []})
    return out


def refresh_health(cfg, rooms) -> dict:
    """Пересчитать снимок СЕЙЧАС (тесты, сторож, отчёты). Возвращает данные снимка."""
    rooms = [r for r in (rooms or []) if isinstance(r, dict) and r.get("id")]
    key = _health_key(cfg, rooms)
    data = _compute_health(cfg, rooms)
    with _HEALTH_LOCK:
        _HEALTH[key] = {"at": time.time(), "data": data}
    _write_health(cfg, key, data)
    return _public(data)


def attach(cfg, room, detail, ids=None) -> dict:
    """Поставить в деталь задачи `usage` и `wrong_model` (K1). Сбой — не роняет страницу."""
    if not isinstance(detail, dict):
        return {}
    ids = ids or usage_ids(detail)
    try:
        data = summarize(cfg, room, ids)
    except Exception:                        # noqa: BLE001 - расход вторичен для страницы
        return {}
    detail["usage"] = data["usage"]
    detail["wrong_model"] = data["wrong_model"]
    return data


def usage_ids(detail) -> list:
    """Карточки задачи из детали и реестра — без повторов (корень и дерево)."""
    out: list = []

    def add(value):
        text = str(value or "")
        if text and text not in out:
            out.append(text)

    add((detail or {}).get("id"))
    for node in (detail or {}).get("tree") or []:
        if isinstance(node, dict):
            add(node.get("id"))
    for node in (detail or {}).get("tasks") or []:
        if isinstance(node, dict):
            add(node.get("id"))
    return out


def all_cards(cfg, room) -> list:
    """Все карточки комнаты (для «Проверок системы» и health)."""
    try:
        return [str(c) for c in models.card_map(cfg, room) or {}]
    except Exception:                        # noqa: BLE001 - доска вторична
        return []


def room_summary(cfg, room) -> dict:
    """Тот же K1 по всей комнате — одна цифра для health, «Проверок системы», лимитов."""
    return summarize(cfg, room, all_cards(cfg, room))


__all__ = ["attach", "summarize", "usage_ids", "all_cards", "room_summary", "MAX_CARDS",
           "VERDICTS", "health_state", "refresh_health", "reset_cache", "wrong_text"]
