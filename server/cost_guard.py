# -*- coding: utf-8 -*-
"""Защита денег: лимит стоимости, предупреждение о росте, снимок для health (волна 34, A2).

Дефекты Д83 д, е. Что делает модуль:

* **Лимит стоимости** карточки и задачи — настройка КОМНАТЫ в
  ``<данные>/state/<комната>/cost_guard.json``. Умолчание — ``off`` (лимит выключен:
  решение Михаила, самому не включать). Режимы: ``off`` / ``warn`` (только сказать) /
  ``stop`` (остановить штатным способом сторожа и спросить человека).
* **Предупреждение «расход растёт быстрее нормы»**: последний запуск дороже среднего
  предыдущих в ``GROWTH_RATIO`` раза (и суммы заметные) — строка в ``/api/health`` и
  в «Проверках системы».
* **Снимок** ``<данные>/state/cost_guard/last.json`` пишет сторож (watcher) раз в
  ``COST_TICK`` секунд; health и «Проверки системы» читают только его — опрос страницы
  не ходит в ``state.db``.

Правила, зашитые в модуль:

* только чтение чужих данных: доска и ``state.db`` открываются ``mode=ro``;
* режим ``off`` не считает расход вообще (никакой работы на каждом тике);
* остановка — ОДНО действие штатного сторожа (``engine_write.card_stop``: снять работу
  и поставить паузу), без ``taskkill`` и без правки доски напрямую;
* ничего не выдумываем: нет доски/сессии — честно ``source: none`` и пустой список;
* наружу не уходят полные пути пользователя и ключи — только цифры и короткие тексты.

Запуск тестов::

    python -m unittest tests.test_w34_cost -v
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

try:                                        # пакетный и «плоский» импорт
    from . import statefiles as sf
    from .http_util import ApiError
except ImportError:                         # pragma: no cover
    import statefiles as sf                 # type: ignore
    from http_util import ApiError          # type: ignore

#: режимы лимита: выключен / только предупредить / остановить карточку
MODES = ("off", "warn", "stop")
MODE_LABELS = {"off": "выключен", "warn": "только предупреждать",
               "stop": "останавливать карточку"}
MODE_HINTS = {
    "off": "Расход считается, но ничего не останавливается.",
    "warn": "При превышении лимита приложение показывает предупреждение, работа идёт дальше.",
    "stop": "При превышении карточка останавливается, человеку задаётся вопрос «Продолжить / Остановить».",
}
DEFAULT_MODE = "off"
#: как человек (и интерфейс) может называть режим словами — приводим к id
MODE_ALIASES = {"off": "off", "выкл": "off", "выключен": "off", "выключено": "off",
                "нет": "off", "none": "off",
                "warn": "warn", "предупредить": "warn", "предупреждать": "warn",
                "только предупреждать": "warn",
                "stop": "stop", "стоп": "stop", "остановить": "stop", "останавливать": "stop"}
#: потолки по умолчанию — ноль: «лимит не задан» (ничего не останавливаем)
DEFAULT_CARD_USD = 0.0
DEFAULT_TASK_USD = 0.0
#: защита от опечатки: больше этого лимит не принимаем
LIMIT_MAX_USD = 10000.0
#: «расход растёт быстрее нормы»: во сколько раз последний запуск дороже среднего
GROWTH_RATIO = 1.5
#: порог, ниже которого о росте не говорим (мелкие суммы — шум)
GROWTH_MIN_USD = 0.02
GROWTH_BASE_USD = 0.005
#: сколько прошлых запусков берём для «нормы»
GROWTH_BASE_RUNS = 5
#: как часто watcher пересчитывает расход (сек) — сам лимит по умолчанию выключен
COST_TICK = 60.0
#: кеш чтения сессии из state.db (сек): один проход не дёргает диск на каждую карточку
SESSION_TTL = 120.0
#: сколько карточек разбираем за проход (защита от гигантской комнаты)
MAX_CARDS = 400
#: маркер вопроса человеку — тот же, что разбирает `server/answers.py`
LEAD_QUESTION_MARK = "[Руководитель · вопрос]"
#: префикс служебной записи в ветке
NOTE_PREFIX = "[Лимит стоимости]"

_SESSIONS: dict = {}


# ------------------------------------------------------------------ мелочи

def _num(value) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def money(value) -> str:
    """Сумма по-русски: ``1.236`` → «$1,24» (мелкие — с тремя знаками)."""
    n = _num(value)
    if n and n < 0.01:
        return "$%.3f" % n
    return "$%.2f" % n


def _one_line(text) -> str:
    return " ".join(str(text or "").split())


def runs_ru(count: int) -> str:
    """«1 запуск / 2 запуска / 5 запусков» — без «запуск(ов)»."""
    n = abs(int(count or 0)) % 100
    if 11 <= n <= 14:
        return "запусков"
    n %= 10
    return "запуск" if n == 1 else ("запуска" if 2 <= n <= 4 else "запусков")


# ------------------------------------------------------- нормализация A1

def model_key(value) -> str:
    """Имя модели для сравнения — ОТ пакета A1 (ленивый импорт, try/except).

    Согласованная сигнатура: ``normalize_model_name(value) -> str`` в
    ``server/agent_models.py`` (A1). Пока A1 не сдал — берём ``model_guard.canon_model``
    (он же нормализует регистр/пробелы/`:latest`), а в самом крайнем случае —
    собственное «нижний регистр + пробелы». Ничего не угадываем: разные модели
    (``qwen36`` / ``qwen36v``) остаются разными, пока A1 не скажет иначе.
    """
    text = value
    if isinstance(value, dict):
        text = value.get("model")
    for module_name, names in (("agent_models", ("normalize_model_name", "model_key")),
                               ("model_guard", ("canon_model",))):
        try:
            mod = _module(module_name)
        except Exception:                    # noqa: BLE001 - модуля нет: пробуем дальше
            continue
        for name in names:
            func = getattr(mod, name, None)
            if not callable(func):
                continue
            try:
                out = func(text)
            except Exception:                # noqa: BLE001 - чужая функция упала
                continue
            if isinstance(out, str):
                return out
    return " ".join(str(text or "").strip().lower().split())


def _module(name: str):
    """Ленивый импорт модуля приложения (пакетный или «плоский»)."""
    try:
        return __import__(name, globals(), locals(), ["*"], 1)
    except ImportError:
        return __import__(name, globals(), locals(), ["*"], 0)


def same_name(expected, actual) -> bool:
    """Одно и то же имя модели по нормализации A1 (для ``label_only``)."""
    left = model_key(expected)
    right = model_key(actual)
    return bool(left) and left == right


# ---------------------------------------------------------------- настройки

def settings_path(cfg, room_id) -> Path:
    """Файл настроек лимита комнаты — в данных приложения, не в профилях Hermes."""
    return Path(cfg.state_dir) / str(room_id) / "cost_guard.json"


def default_settings() -> dict:
    """Умолчание комнаты: лимит ВЫКЛЮЧЕН (решение Михаила), потолки не заданы."""
    return {"mode": DEFAULT_MODE, "card_usd": DEFAULT_CARD_USD,
            "task_usd": DEFAULT_TASK_USD, "updated_at": 0}


def normalize_settings(payload) -> dict:
    """Проверить настройку: режим из ``MODES``, потолки — 0…``LIMIT_MAX_USD``."""
    src = payload if isinstance(payload, dict) else {}
    mode = str(src.get("mode") or DEFAULT_MODE).strip().lower()
    mode = MODE_ALIASES.get(mode, mode)
    if mode not in MODES:
        mode = DEFAULT_MODE
    out = {"mode": mode, "card_usd": 0.0, "task_usd": 0.0,
           "updated_at": _int(src.get("updated_at")) or int(time.time())}
    for key in ("card_usd", "task_usd"):
        value = _num(src.get(key))
        if value > 0:
            out[key] = round(min(value, LIMIT_MAX_USD), 4)
    return out


def load_settings(cfg, room_id) -> dict:
    """Настройка комнаты; файла нет — умолчание «выключено» (и это не ошибка)."""
    path = settings_path(cfg, room_id)
    try:
        data, info = sf.read_json_doc(path, None)
    except Exception:                        # noqa: BLE001 - настройка вторична
        return default_settings()
    if info.get("state") == "corrupt":
        try:
            sf.quarantine(path)
        except Exception:                    # noqa: BLE001 - копию сделать не вышло
            pass
        return default_settings()
    if not isinstance(data, dict):
        return default_settings()
    return normalize_settings(data)


def save_settings(cfg, room_id, payload) -> dict:
    """Сохранить настройку атомарно (проверенные значения, ничего лишнего)."""
    value = normalize_settings(payload)
    value["updated_at"] = int(time.time())
    sf.write_json_atomic(settings_path(cfg, room_id), value)
    return value


def limits_of(settings: dict) -> dict:
    """Потолки из настройки + режим — одной строкой для ответов API."""
    data = normalize_settings(settings)
    return {"mode": data["mode"], "mode_label": MODE_LABELS[data["mode"]],
            "card_usd": data["card_usd"], "task_usd": data["task_usd"],
            "on": data["mode"] != "off"}


# ------------------------------------------------------------------ расход

def _board(cfg, room) -> str:
    return str((room or {}).get("board") or getattr(cfg, "board", "") or "team")


def _connect(cfg, board: str):
    """Доска Hermes только на чтение (``mode=ro``); нет файла — ``None``."""
    maker = getattr(cfg, "kanban_db", None)
    if not callable(maker):
        return None
    try:
        path = Path(maker(board))
    except Exception:                        # noqa: BLE001 - путь не повод для 500
        return None
    if not path.is_file():
        return None
    try:
        con = sqlite3.connect("file:%s?mode=ro" % path.as_posix(), uri=True, timeout=3)
    except sqlite3.Error:
        return None
    con.row_factory = sqlite3.Row
    return con


def _card_ids(cfg, room, board: str) -> dict:
    """``{card_id: карточка}`` комнаты (tenant ``room:<id>``, иначе деревья реестра)."""
    if getattr(cfg, "mock", False) or getattr(cfg, "demo", False):
        return {}
    try:
        models = _module("agent_models")
        return dict(models.card_map(cfg, room, board=board) or {})
    except Exception:                        # noqa: BLE001 - доска вторична
        return {}


def _rows(con, sql: str, params) -> list:
    try:
        return con.execute(sql, params).fetchall()
    except sqlite3.Error:
        return []


def _titles(con, ids) -> dict:
    clean = [str(i) for i in ids if i]
    if not clean:
        return {}
    marks = ",".join("?" for _ in clean)
    out = {}
    for row in _rows(con, "SELECT id, title FROM tasks WHERE id IN (%s)" % marks, clean):
        out[str(row["id"])] = str(row["title"] or "")
    return out


def _roots(con, ids) -> dict:
    """Корень задачи для каждой карточки (по ``task_links.parent_id``), с кешем."""
    out: dict = {}
    for cid in [str(i) for i in ids if i]:
        current, seen = cid, set()
        while current and current not in seen and len(seen) < 20:
            seen.add(current)
            rows = _rows(con, "SELECT parent_id FROM task_links WHERE child_id = ? LIMIT 1",
                         (current,))
            parent = str(rows[0]["parent_id"] or "") if rows else ""
            if not parent:
                break
            current = parent
        out[cid] = current or cid
    return out


def _runs(con, ids) -> dict:
    """Запуски карточек: ``{card_id: [(profile, session_id, run_id)]}`` (старые первыми)."""
    clean = [str(i) for i in ids if i]
    if not clean:
        return {}
    marks = ",".join("?" for _ in clean)
    out: dict = {}
    for row in _rows(con, "SELECT id, task_id, profile, metadata FROM task_runs "
                          "WHERE task_id IN (%s) ORDER BY id" % marks, clean):
        sid = _session_id(row["metadata"])
        if not sid:
            continue
        out.setdefault(str(row["task_id"]), []).append(
            (str(row["profile"] or ""), sid, _int(row["id"])))
    return out


def _session_id(metadata) -> str:
    """``session_id`` из метаданных запуска (JSON или строка) — без выдумывания."""
    raw = metadata
    if isinstance(raw, dict):
        return str(raw.get("session_id") or "").strip()
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return ""
    return str((data or {}).get("session_id") or "").strip() if isinstance(data, dict) else ""


def _state_path(cfg, profile) -> Path:
    """``state.db`` профиля — той же раскладкой, что у ``agent_models.state_path``."""
    try:
        return Path(_module("agent_models").state_path(cfg, profile))
    except Exception:                        # noqa: BLE001 - профилей нет
        root = Path(getattr(cfg, "hermes_home", "") or ".")
        name = str(profile or "").strip()
        if name in ("", "default"):
            return root / "state.db"
        return root / "profiles" / name / "state.db"


def session_spend(cfg, profile, session_id, *, now=None) -> dict:
    """Вызовы, токены, деньги и время сессии из ``state.db`` профиля (``mode=ro``).

    Кеш ``SESSION_TTL``: за один проход сторожа одна и та же сессия не читается дважды.
    Нет файла/колонок — пустой словарь (не выдумываем нули вместо данных).
    """
    sid = str(session_id or "").strip()
    if not sid:
        return {}
    path = _state_path(cfg, profile)
    key = (str(path), sid)
    stamp = float(now or time.time())
    hit = _SESSIONS.get(key)
    if hit and stamp - float(hit[0] or 0) < SESSION_TTL:
        return dict(hit[1])
    out: dict = {}
    try:
        if path.is_file():
            con = sqlite3.connect("file:%s?mode=ro" % path.as_posix(), uri=True, timeout=5)
            try:
                con.row_factory = sqlite3.Row
                cols = {str(row[1]) for row in _rows(con, "PRAGMA table_info(sessions)", [])}
                wanted = [c for c in ("model", "billing_provider", "estimated_cost_usd",
                                      "api_call_count", "input_tokens", "output_tokens",
                                      "cache_read_tokens", "cache_write_tokens",
                                      "started_at") if c in cols]
                if wanted:
                    row = con.execute("SELECT %s FROM sessions WHERE id = ?"
                                      % ", ".join(wanted), (sid,)).fetchone()
                    if row is not None:
                        data = dict(row)
                        out = {
                            "model": str(data.get("model") or "").strip(),
                            "provider": str(data.get("billing_provider") or "").strip(),
                            "calls": _int(data.get("api_call_count")),
                            "input_tokens": _int(data.get("input_tokens")),
                            "output_tokens": _int(data.get("output_tokens")),
                            "cache_read_tokens": _int(data.get("cache_read_tokens")),
                            "cache_write_tokens": _int(data.get("cache_write_tokens")),
                            "cost_usd": None,
                            "at": _int(data.get("started_at")),
                        }
                        if data.get("estimated_cost_usd") not in (None, ""):
                            out["cost_usd"] = round(_num(data["estimated_cost_usd"]), 6)
            finally:
                con.close()
    except Exception:                        # noqa: BLE001 - нет файла/схемы: пусто
        out = {}
    if len(_SESSIONS) > 2000:
        _SESSIONS.clear()
    _SESSIONS[key] = (stamp, dict(out))
    return out


def cards_spend(cfg, room, *, now=None) -> dict:
    """Расход комнаты по карточкам и задачам (только чтение).

    ``{"room", "at", "source", "cards": [...], "tasks": [...], "total_usd", "warnings"}``.
    Карточка: ``{card_id, title, profile, status, root_id, model, provider, calls,
    tokens, cost_usd, runs, runs_detail: [{session_id, cost_usd, calls, tokens, at}]}``.
    """
    room = room if isinstance(room, dict) else {}
    room_id = str(room.get("id") or "")
    stamp = int(now or time.time())
    out = {"room": room_id, "at": stamp, "source": "none", "cards": [], "tasks": [],
           "total_usd": 0.0, "calls": 0, "tokens": 0, "unknown_cost": 0,
           "warnings": [], "checked": 0}
    board = _board(cfg, room)
    cards = _card_ids(cfg, room, board)
    if not cards:
        return out
    con = _connect(cfg, board)
    if con is None:
        out["warnings"].append("доска комнаты не читается — расход не посчитан")
        return out
    try:
        ids = sorted(cards)[:MAX_CARDS]
        runs = _runs(con, ids)
        roots = _roots(con, ids)
        titles = _titles(con, ids)
    finally:
        con.close()
    out["source"] = "state.db"
    tasks: dict = {}
    for cid in ids:
        card = cards.get(cid) or {}
        profile = str(card.get("assignee") or "")
        detail, model, provider = [], "", ""
        calls = tokens = 0
        cost, known = 0.0, True
        for run_profile, sid, run_id in runs.get(cid) or []:
            spend = session_spend(cfg, run_profile or profile, sid, now=stamp)
            if not spend:
                continue
            run_cost = spend.get("cost_usd")
            if run_cost is None:
                known = False
                out["unknown_cost"] += _int(spend.get("calls"))
                run_cost = 0.0
            run_tokens = sum(_int(spend.get(k)) for k in
                             ("input_tokens", "output_tokens",
                              "cache_read_tokens", "cache_write_tokens"))
            calls += _int(spend.get("calls"))
            tokens += run_tokens
            cost += _num(run_cost)
            model = model or str(spend.get("model") or "")
            provider = provider or str(spend.get("provider") or "")
            detail.append({"run_id": run_id, "session_id": sid, "profile": run_profile or profile,
                           "cost_usd": round(_num(run_cost), 6), "calls": _int(spend.get("calls")),
                           "tokens": run_tokens, "at": _int(spend.get("at")),
                           "model": str(spend.get("model") or "")})
        if not detail:
            continue
        out["checked"] += 1
        root = roots.get(cid) or cid
        item = {"card_id": cid, "title": titles.get(cid) or "", "profile": profile,
                "status": str(card.get("status") or ""), "root_id": root,
                "model": model, "provider": provider, "calls": calls, "tokens": tokens,
                "cost_usd": round(cost, 6), "cost_known": known,
                "runs": len(detail), "runs_detail": detail}
        out["cards"].append(item)
        out["total_usd"] += cost
        out["calls"] += calls
        out["tokens"] += tokens
        task = tasks.get(root)
        if task is None:
            task = {"root_id": root, "cost_usd": 0.0, "calls": 0, "tokens": 0,
                    "cards": 0, "runs_detail": []}
            tasks[root] = task
        task["cost_usd"] += cost
        task["calls"] += calls
        task["tokens"] += tokens
        task["cards"] += 1
        task["runs_detail"].extend(detail)
    out["cards"].sort(key=lambda c: (-c["cost_usd"], c["card_id"]))
    for task in tasks.values():
        task["cost_usd"] = round(task["cost_usd"], 6)
        task["runs"] = len(task["runs_detail"])
    out["tasks"] = sorted(tasks.values(), key=lambda t: (-t["cost_usd"], t["root_id"]))
    out["total_usd"] = round(out["total_usd"], 6)
    return out


# --------------------------------------------------------------- рост расхода

def growth_findings(spend: dict) -> list:
    """«Расход растёт быстрее нормы»: последний запуск против среднего предыдущих.

    Считается по каждой задаче: берём до ``GROWTH_BASE_RUNS`` прошлых запусков (по
    времени), среднее и сравниваем с последним. Мелкие суммы (ниже
    ``GROWTH_MIN_USD``/``GROWTH_BASE_USD``) не считаем ростом — это шум.
    """
    out: list = []
    for task in (spend or {}).get("tasks") or []:
        runs = [r for r in (task.get("runs_detail") or []) if _num(r.get("cost_usd")) >= 0]
        runs.sort(key=lambda r: (_int(r.get("at")), str(r.get("session_id") or "")))
        if len(runs) < 2:
            continue
        last = runs[-1]
        base = runs[:-1][-GROWTH_BASE_RUNS:]
        if not base:
            continue
        avg = sum(_num(r.get("cost_usd")) for r in base) / float(len(base))
        last_cost = _num(last.get("cost_usd"))
        if avg < GROWTH_BASE_USD or last_cost < GROWTH_MIN_USD:
            continue
        if last_cost < avg * GROWTH_RATIO:
            continue
        out.append({"root_id": str(task.get("root_id") or ""), "card_id": str(runs[-1].get("session_id") or ""),
                    "last_usd": round(last_cost, 6), "avg_usd": round(avg, 6),
                    "ratio": round(last_cost / avg, 2) if avg else 0,
                    "runs": len(runs),
                    "text": "Расход растёт быстрее нормы: последний запуск %s при среднем %s "
                            "(%s ×, запусков %d)" % (money(last_cost), money(avg),
                                                     ("%.1f" % (last_cost / avg)) if avg else "—",
                                                     len(runs))})
    out.sort(key=lambda g: -_num(g.get("last_usd")))
    return out


# ------------------------------------------------------------------ лимиты

def over_limits(spend: dict, settings: dict) -> dict:
    """Что вышло за потолок: ``{"cards": [...], "tasks": [...]}`` (только при лимите > 0)."""
    data = normalize_settings(settings)
    card_usd, task_usd = data["card_usd"], data["task_usd"]
    cards, tasks = [], []
    if card_usd > 0:
        for card in (spend or {}).get("cards") or []:
            if _num(card.get("cost_usd")) > card_usd:
                cards.append(dict(card, limit_usd=card_usd))
    if task_usd > 0:
        by_root: dict = {}
        for card in (spend or {}).get("cards") or []:
            by_root.setdefault(str(card.get("root_id") or ""), []).append(card)
        for task in (spend or {}).get("tasks") or []:
            if _num(task.get("cost_usd")) > task_usd:
                root = str(task.get("root_id") or "")
                tasks.append(dict(task, limit_usd=task_usd,
                                  cards_list=by_root.get(root) or []))
    return {"cards": cards, "tasks": tasks}


#: статусы, в которых карточку ещё можно остановить (завершённые не трогаем)
STOPPABLE = ("triage", "todo", "ready", "blocked", "queued", "scheduled", "review", "running")


def _to_stop(over: dict) -> list:
    """Карточки к остановке: превысившие свой потолок или потолок задачи (без повторов).

    Потолок карточки — останавливаем саму карточку. Потолок задачи — самую дорогую
    карточку задачи, которая ещё может работать (именно она и жжёт дальше).
    """
    out: dict = {}
    for card in over.get("cards") or []:
        if str(card.get("status") or "") not in STOPPABLE:
            continue
        out[str(card.get("card_id") or "")] = {
            "card": card, "limit_usd": _num(card.get("limit_usd")), "kind": "card"}
    for task in over.get("tasks") or []:
        limit = _num(task.get("limit_usd"))
        alive = [c for c in (task.get("cards_list") or [])
                 if str(c.get("status") or "") in STOPPABLE]
        alive.sort(key=lambda c: (-_num(c.get("cost_usd")), str(c.get("card_id") or "")))
        for card in alive[:1]:
            cid = str(card.get("card_id") or "")
            if not cid or cid in out:
                continue
            out[cid] = {"card": card, "limit_usd": limit, "kind": "task"}
    return [dict(item, card_id=cid) for cid, item in out.items() if cid]


# ------------------------------------------------------------------ остановка

def _engine_write():
    try:
        from . import engine_write as mod
    except ImportError:                      # pragma: no cover - плоский импорт
        import engine_write as mod           # type: ignore
    return mod


def _guard():
    """``model_guard`` (сторож) ленивым импортом: свои метки и журнал — там."""
    return _module("model_guard")


def _question_text(card: dict, *, spent: float, limit: float, kind: str) -> str:
    """Текст вопроса человеку: варианты А)/Б) — их разбирает общий механизм ответов."""
    what = "карточка" if kind == "card" else "задача"
    return ("%s Потолок стоимости: %s %s потратила %s при потолке %s. Что делаем? "
            "А) Продолжить — вернуть карточку в работу на прежней модели. "
            "Б) Остановить — оставить её на паузе и не тратить дальше."
            % (LEAD_QUESTION_MARK, what, str(card.get("card_id") or ""),
               money(spent), money(limit)))


def _stopped_path(cfg, room_id) -> Path:
    """Реестр карточек, остановленных ИМЕННО по потолку стоимости (для «Продолжить»)."""
    return Path(cfg.state_dir) / str(room_id) / "cost_guard_stopped.json"


def cost_stopped(cfg, room_id) -> dict:
    """``{card_id: {at, cost_usd, limit_usd, root_id, kind}}`` — остановленные по лимиту."""
    try:
        data, info = sf.read_json_doc(_stopped_path(cfg, room_id), None)
    except Exception:                        # noqa: BLE001 - реестр вторичен
        return {}
    items = (data or {}).get("cards") if isinstance(data, dict) else None
    if not isinstance(items, dict):
        return {}
    # старые записи не копим: через 7 суток карточка уже не «только что остановлена»
    cut = int(time.time()) - 7 * 86400
    return {str(k): v for k, v in items.items()
            if isinstance(v, dict) and _int(v.get("at")) >= cut}


def _save_cost_stopped(cfg, room_id, items: dict) -> None:
    try:
        sf.write_json_atomic(_stopped_path(cfg, room_id),
                             {"cards": items, "updated_at": int(time.time())})
    except Exception:                        # noqa: BLE001 - реестр вторичен
        pass


def remember_cost_stopped(cfg, room_id, card_id, *, cost_usd: float, limit_usd: float,
                          root_id: str = "", kind: str = "card") -> None:
    items = cost_stopped(cfg, room_id)
    items[str(card_id)] = {"at": int(time.time()), "cost_usd": round(_num(cost_usd), 6),
                           "limit_usd": round(_num(limit_usd), 6),
                           "root_id": str(root_id or ""), "kind": str(kind or "card")}
    _save_cost_stopped(cfg, room_id, items)


def forget_cost_stopped(cfg, room_id, card_id) -> None:
    items = cost_stopped(cfg, room_id)
    if str(card_id) in items:
        items.pop(str(card_id), None)
        _save_cost_stopped(cfg, room_id, items)


#: как часто повторять неудавшуюся остановку по потолку (W34-F1)
STOP_RETRY_S = 300


def _failed_path(cfg, room_id) -> Path:
    return Path(cfg.state_dir) / str(room_id) / "cost_guard_failed.json"


def cost_failed(cfg, room_id) -> dict:
    """Карточки, которые не удалось остановить по потолку (не «остановлены»)."""
    try:
        data = sf.read_json(_failed_path(cfg, room_id), {})
    except Exception:                        # noqa: BLE001 - файл вторичен
        return {}
    items = (data or {}).get("cards") if isinstance(data, dict) else {}
    return {str(k): v for k, v in (items or {}).items() if isinstance(v, dict)}


def _save_cost_failed(cfg, room_id, items: dict) -> None:
    try:
        sf.write_json_atomic(_failed_path(cfg, room_id),
                             {"cards": items, "updated_at": int(time.time())})
    except Exception:                        # noqa: BLE001 - реестр вторичен
        pass


def remember_cost_failed(cfg, room_id, card_id, *, spent: float, limit: float,
                         root_id: str = "", kind: str = "card", status: str = "",
                         error: str = "") -> dict:
    items = cost_failed(cfg, room_id)
    prev = items.get(str(card_id)) or {}
    entry = {"at": int(time.time()), "since": int(prev.get("since") or time.time()),
             "attempts": int(prev.get("attempts") or 0) + 1,
             "cost_usd": round(_num(spent), 6), "limit_usd": round(_num(limit), 6),
             "root_id": str(root_id or ""), "kind": str(kind or "card"),
             "status": str(status or ""), "error": str(error or "")[:200]}
    items[str(card_id)] = entry
    _save_cost_failed(cfg, room_id, items)
    return entry


def forget_cost_failed(cfg, room_id, card_id) -> None:
    items = cost_failed(cfg, room_id)
    if str(card_id) in items:
        items.pop(str(card_id), None)
        _save_cost_failed(cfg, room_id, items)


def stop_failures(cfg, room_id) -> list:
    """Список «не удалось остановить» для health/«Проверок»/детали."""
    out = []
    for cid, entry in cost_failed(cfg, room_id).items():
        out.append({"card_id": str(cid), "at": int(entry.get("at") or 0),
                    "since": int(entry.get("since") or 0),
                    "attempts": int(entry.get("attempts") or 0),
                    "status": str(entry.get("status") or ""),
                    "error": str(entry.get("error") or ""),
                    "cost_usd": _num(entry.get("cost_usd")),
                    "limit_usd": _num(entry.get("limit_usd")),
                    "root_id": str(entry.get("root_id") or "")})
    out.sort(key=lambda i: -int(i.get("at") or 0))
    return out


#: слова, которыми человек выбирает «Продолжить» (та же логика, что у сторожа моделей)
RESUME_WORDS = ("продолж", "продолжить", "возобнов", "дальше", "поехали")


def resume_if_asked(cfg, room, root_id, text) -> list:
    """Ответ «Продолжить» на вопрос о потолке возвращает карточку в работу.

    Зовётся из обработчика ответов (`server/routes_write.py`, действие ``answer``).
    Трогает ТОЛЬКО карточки, остановленные по потолку стоимости (свой реестр), а не
    остановленные человеком вручную. Штатный механизм — ``model_guard.card_resume``.
    """
    low = " ".join(str(text or "").lower().split())
    if not low or not any(word in low for word in RESUME_WORDS):
        return []
    room = room if isinstance(room, dict) else {}
    room_id = str(room.get("id") or "")
    if not room_id:
        return []
    items = cost_stopped(cfg, room_id)
    if not items:
        return []
    target = str(root_id or "")
    chosen = [cid for cid, item in items.items()
              if str(item.get("root_id") or "") in (target, "") or cid == target]
    if not chosen:
        return []
    try:
        guard = _guard()
        card_resume = getattr(guard, "card_resume")
    except Exception:                        # noqa: BLE001 - сторожа нет
        return []
    board = _board(cfg, room)
    resumed = []
    for cid in sorted(chosen):
        try:
            res = card_resume(cfg, room, board, cid, note="продолжаем по вашему ответу",
                              dispatch=False) or {}
        except Exception:                    # noqa: BLE001 - одна карточка не мешает другим
            continue
        if res.get("ok"):
            resumed.append(cid)
            forget_cost_stopped(cfg, room_id, cid)
    return resumed


def _note(cfg, room, root_id, text) -> bool:
    """Записать вопрос в ветку задачи от лица руководителя (тот же путь, что у сторожа)."""
    lead = str((room or {}).get("orchestrator") or "").strip()
    target = str(root_id or "").strip()
    if not lead or not target:
        return False
    try:
        _engine_write().act(cfg, _board(cfg, room), target, "comment",
                            text=text, task_id=target, author=lead)
        return True
    except Exception:                        # noqa: BLE001 - сообщение вторично
        return False


def stop_card(cfg, room, card: dict, *, spent: float, limit: float, kind: str,
              now=None) -> dict:
    """Остановить карточку штатным способом сторожа и спросить человека.

    Одно действие ``engine_write.card_stop`` (снять работу + пауза) — то же, что делает
    кнопка «Остановить» и сторож моделей. Никаких ``taskkill`` и правок доски напрямую.
    """
    room = room if isinstance(room, dict) else {}
    room_id = str(room.get("id") or "")
    cid = str(card.get("card_id") or "")
    board = _board(cfg, room)
    result = {"card_id": cid, "stopped": False, "asked": False, "error": "",
              "status": "", "attempts": 0}
    if not cid or not room_id:
        result["error"] = "нечего останавливать"
        return result
    res: dict = {}
    try:
        res = _engine_write().card_stop(cfg, board, cid,
                                        reason="потолок стоимости", kind="needs_input") or {}
    except Exception as exc:                 # noqa: BLE001 - честно: остановить не вышло
        result["error"] = str(exc)[:200]
    status = str(res.get("status") or "")
    held = bool(res.get("held")) or status in ("blocked", "todo")
    result["status"] = status
    if not held:
        # W34-F1 / C-07: НЕ «остановлено». Карточка снова в очереди и может работать,
        # поэтому не помечаем stopped, не пишем вопрос и не врём health.
        entry = remember_cost_failed(cfg, room_id, cid, spent=spent, limit=limit,
                                     root_id=str(card.get("root_id") or ""), kind=kind,
                                     status=status,
                                     error=result["error"] or str(res.get("detail") or ""))
        result["attempts"] = int(entry.get("attempts") or 0)
        if not result["error"]:
            result["error"] = ("карточка снова в очереди (%s)" % status) if status else \
                "движок не удержал карточку"
        try:
            guard_mod = _guard()
            guard_mod.record(cfg, room_id, "cost_stop_failed", card_id=cid,
                             root_id=str(card.get("root_id") or ""),
                             profile=str(card.get("profile") or ""),
                             actual={"provider": card.get("provider"),
                                     "model": card.get("model")},
                             cost_usd=spent,
                             text=("НЕ УДАЛОСЬ остановить карточку %s по потолку стоимости: "
                                   "%s (попытка %d)" % (cid, result["error"],
                                                        result["attempts"])))
        except Exception:                    # noqa: BLE001 - лента вторична
            pass
        return result
    # Остановили и удержали — только теперь это «остановлено».
    result["stopped"] = True
    forget_cost_failed(cfg, room_id, cid)
    try:
        remember_cost_stopped(cfg, room_id, cid, cost_usd=spent, limit_usd=limit,
                              root_id=str(card.get("root_id") or ""), kind=kind)
    except Exception as exc:                 # noqa: BLE001 - реестр важен, но не рушит ответ
        result["error"] = str(exc)[:200]
    guard = None
    try:
        guard = _guard()
    except Exception:                        # noqa: BLE001 - без журнала сторожа живём
        guard = None
    if guard is not None:
        try:
            # `by="user"` — так остановку видят «Продолжить» и возобновление сообщением
            # в ветке (server/model_guard.stopped_by_user); причина названа честно.
            guard.mark_stopped(cfg, room_id, cid, by="user",
                               reason="потолок стоимости: %s из %s" % (money(spent), money(limit)),
                               model=str(card.get("model") or ""),
                               provider=str(card.get("provider") or ""), cost_usd=spent)
        except Exception:                    # noqa: BLE001 - метка вторична
            pass
        try:
            guard.record(cfg, room_id, "cost_stopped", card_id=cid,
                         root_id=str(card.get("root_id") or ""),
                         profile=str(card.get("profile") or ""),
                         actual={"provider": card.get("provider"), "model": card.get("model")},
                         cost_usd=spent,
                         text="Карточка %s остановлена по потолку стоимости: %s при потолке %s"
                              % (cid, money(spent), money(limit)))
        except Exception:                    # noqa: BLE001 - лента вторична
            pass
    result["asked"] = _note(cfg, room, str(card.get("root_id") or cid),
                            _question_text(card, spent=spent, limit=limit, kind=kind))
    return result


def tick(cfg, room, *, now=None) -> dict:
    """Один проход защиты денег по комнате (то, что зовёт сторож раз в ``COST_TICK``).

    Режим ``off`` (умолчание) работу не делает: расход не считается.
    """
    room = room if isinstance(room, dict) else {}
    room_id = str(room.get("id") or "")
    stamp = int(now or time.time())
    settings = load_settings(cfg, room_id)
    stats = {"room": room_id, "mode": settings["mode"], "at": stamp, "checked": 0,
             "stopped": [], "stop_failed": [], "warned": [], "growth": [], "total_usd": 0.0,
             "errors": []}
    if settings["mode"] == "off":
        stats["skipped"] = "off"
        return stats
    try:
        spend = cards_spend(cfg, room, now=stamp)
    except Exception as exc:                 # noqa: BLE001 - проход не должен падать
        stats["errors"].append(str(exc)[:200])
        return stats
    stats["checked"] = _int(spend.get("checked"))
    stats["total_usd"] = _num(spend.get("total_usd"))
    stats["growth"] = growth_findings(spend)
    over = over_limits(spend, settings)
    for item in over.get("cards") or []:
        stats["warned"].append({"card_id": item.get("card_id"), "cost_usd": item.get("cost_usd"),
                                "limit_usd": item.get("limit_usd"), "kind": "card"})
    for item in over.get("tasks") or []:
        stats["warned"].append({"root_id": item.get("root_id"), "cost_usd": item.get("cost_usd"),
                                "limit_usd": item.get("limit_usd"), "kind": "task"})
    if settings["mode"] == "stop":
        already = cost_stopped(cfg, room_id)     # по одной карточке не спрашиваем дважды
        failed = cost_failed(cfg, room_id)       # не долбим остановку каждую минуту
        for item in _to_stop(over):
            card = item.get("card") or {}
            cid = str(card.get("card_id") or "")
            if not card or cid in already:
                continue
            prev = failed.get(cid) or {}
            if prev and stamp - _int(prev.get("at")) < STOP_RETRY_S:
                continue
            res = stop_card(cfg, room, card, spent=_num(card.get("cost_usd")),
                            limit=_num(item.get("limit_usd")), kind=str(item.get("kind") or "card"),
                            now=stamp)
            if res.get("stopped"):
                stats["stopped"].append(res)
            elif res.get("error"):
                stats["stop_failed"].append(res)
    return stats


def tick_all(cfg, rooms=None, *, now=None) -> dict:
    """Проход по всем комнатам + снимок для health («Проверок системы»)."""
    stamp = int(now or time.time())
    if rooms is None:
        try:
            rooms = _module("rooms").list_rooms(cfg) or []
        except Exception:                    # noqa: BLE001 - реестр может быть занят
            rooms = []
    stats = {"at": stamp, "rooms": [], "checked": 0, "stopped": 0, "stop_failed": 0,
             "warned": 0, "errors": 0, "skipped": 0}
    for room in rooms:
        if not isinstance(room, dict) or room.get("archived"):
            continue
        try:
            res = tick(cfg, room, now=stamp)
        except Exception as exc:             # noqa: BLE001 - комната проход не валит
            stats["errors"] += 1
            stats["last_error"] = ("комната %s: %s" % (room.get("id"), str(exc)))[:300]
            continue
        stats["rooms"].append({"id": str(room.get("id") or ""), "mode": res.get("mode"),
                               "checked": _int(res.get("checked")),
                               "total_usd": _num(res.get("total_usd")),
                               "stopped": len(res.get("stopped") or []),
                               "stop_failed": [f for f in (res.get("stop_failed") or [])
                                               if isinstance(f, dict)][:20],
                               "warned": [w for w in (res.get("warned") or [])
                                          if isinstance(w, dict)][:50],
                               "growth": res.get("growth") or [],
                               "skipped": res.get("skipped") or ""})
        stats["checked"] += _int(res.get("checked"))
        stats["stopped"] += len(res.get("stopped") or [])
        stats["stop_failed"] += len(res.get("stop_failed") or [])
        stats["warned"] += len(res.get("warned") or [])
        if res.get("skipped") == "off":
            stats["skipped"] += 1
    save_snapshot(cfg, stats)
    return stats


# ------------------------------------------------------------------ снимок

def snapshot_path(cfg) -> Path:
    return Path(cfg.state_dir) / "cost_guard" / "last.json"


def save_snapshot(cfg, stats: dict) -> None:
    """Снимок для health: пишет только сторож, читают все (маленький файл)."""
    try:
        sf.write_json_atomic(snapshot_path(cfg), stats)
    except Exception:                        # noqa: BLE001 - снимок вторичен
        pass


def read_snapshot(cfg) -> dict:
    try:
        data, info = sf.read_json_doc(snapshot_path(cfg), None)
    except Exception:                        # noqa: BLE001 - снимка нет
        return {}
    return data if isinstance(data, dict) and info.get("state") == "ok" else {}


def health(cfg, *, room=None) -> dict:
    """Строка «расход» для ``/api/health``: режим, карточки сверх потолка, рост.

    Ничего не считает: читает снимок сторожа (``<state>/cost_guard/last.json``).
    """
    snap = read_snapshot(cfg)
    rooms = snap.get("rooms") if isinstance(snap.get("rooms"), list) else []
    if isinstance(room, dict) and room.get("id"):
        rooms = [r for r in rooms if str(r.get("id")) == str(room.get("id"))]
    growth: list = []
    stop_failed: list = []
    over_cards = 0
    over_tasks = 0
    total_usd = 0.0
    modes: dict = {}
    for item in rooms:
        for row in item.get("stop_failed") or []:
            if isinstance(row, dict):
                stop_failed.append(row)
        for row in item.get("warned") or []:
            if not isinstance(row, dict):
                continue
            if str(row.get("kind") or "card") == "task":
                over_tasks += 1
            else:
                over_cards += 1
        total_usd += _num(item.get("total_usd"))
        # Режим берём ИЗ НАСТРОЙКИ (маленький файл), а не из снимка: человек включил
        # лимит — health не должен до минуты показывать «выключен». Цифры — из снимка.
        mode = str(item.get("mode") or "off")
        try:
            mode = str(load_settings(cfg, str(item.get("id") or "")).get("mode") or mode)
        except Exception:                    # noqa: BLE001 - настройка вторична
            pass
        modes[mode] = modes.get(mode, 0) + 1
        for finding in item.get("growth") or []:
            if isinstance(finding, dict):
                growth.append(finding)
    limit_on = any(str(m) in ("warn", "stop") for m in modes)
    warnings: list = []
    if over_cards or over_tasks:
        warnings.append({"code": "cost_over_limit",
                         "message": "Стоимость выше потолка: %d %s%s" % (
                             over_cards,
                             "карточка" if over_cards == 1 else "карточек",
                             (" · задач: %d" % over_tasks) if over_tasks else ""),
                         "detail": {"cards": over_cards, "tasks": over_tasks}})
    for finding in growth[:3]:
        warnings.append({"code": "cost_growth",
                         "message": str(finding.get("text") or "Расход растёт быстрее нормы"),
                         "detail": {"root_id": finding.get("root_id")}})
    if stop_failed:
        warnings.append({"code": "cost_stop_failed",
                         "message": ("Не удалось остановить карточку по потолку: %d — она может "
                                     "продолжать тратить" % len(stop_failed)),
                         "detail": {"cards": [c.get("card_id") for c in stop_failed][:10]}})
    text = ("Лимит стоимости: %s" % ("включён" if limit_on else "выключен"))
    if over_cards or over_tasks:
        text += " · сверх потолка: %d" % (over_cards + over_tasks)
    if stop_failed:
        text += " · НЕ удалось остановить: %d" % len(stop_failed)
    if growth:
        text += " · расход растёт быстрее нормы"
    return {"ok": not growth and not over_cards and not over_tasks and not stop_failed,
            "at": _int(snap.get("at")),
            "limit_on": bool(limit_on), "modes": modes, "over_limit": over_cards + over_tasks,
            "over_cards": over_cards, "over_tasks": over_tasks,
            "stop_failed": stop_failed[:10], "stop_failed_count": len(stop_failed),
            "growth": growth[:10], "growth_count": len(growth),
            "total_usd": round(total_usd, 6), "text": text, "warnings": warnings,
            "snapshot": bool(snap)}


def live_limits(cfg, *, room=None, now=None) -> dict:
    """Свежая (только чтение) сводка по комнатам с ВКЛЮЧЁННЫМ лимитом.

    Нужна «Проверке системы»: снимок сторожа обновляется раз в минуту, а человек,
    только что включивший лимит, должен увидеть цифры сразу. Ничего не останавливает.
    """
    stamp = int(now or time.time())
    out = {"checked": 0, "total_usd": 0.0, "over_cards": 0, "over_tasks": 0,
           "growth": [], "rooms": []}
    rooms = [room] if isinstance(room, dict) and room.get("id") else None
    if rooms is None:
        try:
            rooms = _module("rooms").list_rooms(cfg) or []
        except Exception:                    # noqa: BLE001 - реестр занят
            rooms = []
    for item in rooms:
        if not isinstance(item, dict) or not item.get("id") or item.get("archived"):
            continue
        settings = load_settings(cfg, str(item.get("id")))
        if settings["mode"] == "off":
            continue
        try:
            spend = cards_spend(cfg, item, now=stamp)
        except Exception:                    # noqa: BLE001 - комната не валит проверку
            continue
        over = over_limits(spend, settings)
        growth = growth_findings(spend)
        out["checked"] += _int(spend.get("checked"))
        out["total_usd"] += _num(spend.get("total_usd"))
        out["over_cards"] += len(over.get("cards") or [])
        out["over_tasks"] += len(over.get("tasks") or [])
        out["growth"].extend(growth)
        out["rooms"].append({"id": str(item.get("id")), "checked": _int(spend.get("checked")),
                             "total_usd": _num(spend.get("total_usd")),
                             "over": len(over.get("cards") or []) + len(over.get("tasks") or [])})
    out["total_usd"] = round(out["total_usd"], 6)
    return out


def diag_item(cfg, room=None) -> dict:
    """Пункт «Расход» для «Проверки системы»: статус, число находок, что делать."""
    data = health(cfg, room=room)
    # Лимит включён, а снимок сторожа старый (или его нет) — считаем свежую сводку.
    stale = (not data.get("snapshot")) or (int(time.time()) - _int(data.get("at")) > 3 * COST_TICK)
    if data.get("limit_on") and stale:
        try:
            fresh = live_limits(cfg, room=room)
            data = dict(data, over_cards=fresh["over_cards"], over_tasks=fresh["over_tasks"],
                        over_limit=fresh["over_cards"] + fresh["over_tasks"],
                        growth=fresh["growth"][:10], growth_count=len(fresh["growth"]),
                        total_usd=fresh["total_usd"], live=True)
            data["text"] = "Лимит стоимости: включён · карточек проверено: %d" % fresh["checked"]
            if data["over_limit"]:
                data["text"] += " · сверх потолка: %d" % data["over_limit"]
        except Exception:                    # noqa: BLE001 - покажем снимок, как есть
            pass
    findings = 0
    audit_text = ""
    try:
        audit = _module("audit_spend").latest(cfg)
    except Exception:                        # noqa: BLE001 - аудита ещё не было
        audit = {}
    if isinstance(audit, dict) and audit:
        findings = _int((audit.get("totals") or {}).get("findings"))
        at = _int(audit.get("at"))
        audit_text = " · аудит: %d %s" % (findings, _findings_word(findings)) if findings else \
            " · аудит чистый"
        if at:
            audit_text += " (%s)" % time.strftime("%d.%m %H:%M", time.localtime(at))
    elif data.get("snapshot"):
        audit_text = " · суточный аудит ещё не запускался"
    over = _int(data.get("over_limit"))
    growth = _int(data.get("growth_count"))
    stop_failed = _int(data.get("stop_failed_count"))
    value = "%s · находок: %d%s" % (str(data.get("text") or "данных нет"), findings, audit_text)
    if stop_failed:
        status = "fail"
        hint = ("Не удалось остановить карточек: %d. Они могут продолжать тратить. "
                "Откройте задачу и остановите карточку вручную; сторож повторит попытку "
                "через %d мин." % (stop_failed, max(1, STOP_RETRY_S // 60)))
    elif over:
        status = "fail"
        if "stop" in (data.get("modes") or {}):
            hint = ("Карточки дороже потолка: %d. Откройте задачу — у карточки кнопка "
                    "«Продолжить» (вернуть в работу) или «Остановить» (оставить на паузе)." % over)
        else:
            hint = ("Карточки дороже потолка: %d. Лимит стоит в режиме «предупреждать» — "
                    "работа идёт дальше. Чтобы останавливать, включите режим «останавливать» "
                    "в настройке комнаты." % over)
    elif findings or growth:
        status = "warn"
        hint = ("Есть что посмотреть: находок аудита %d, задач с быстрым ростом расхода %d. "
                "Подробности — в отчёте аудита; лимит включается в настройках комнаты."
                % (findings, growth))
    elif not data.get("snapshot"):
        status = "warn"
        hint = "Сторож ещё не считал расход: цифры появятся после первого прохода (до минуты)."
    else:
        status = "ok"
        hint = ("Расход в норме, лимит стоимости выключен (включается в настройках комнаты)."
                if not data.get("limit_on") else "Расход в норме.")
    details = [str(g.get("text") or "") for g in (data.get("growth") or [])]
    for item in (data.get("stop_failed") or [])[:5]:
        details.append(str(item.get("text") or "не удалось остановить карточку %s"
                           % item.get("card_id")))
    return {"id": "spend", "title": "Расход и лимит стоимости", "status": status,
            "value": value, "hint": hint,
            "details": [line for line in details if line][:5]}


def _findings_word(count: int) -> str:
    n = abs(int(count or 0)) % 100
    if 11 <= n <= 14:
        return "находок"
    n %= 10
    return "находка" if n == 1 else ("находки" if 2 <= n <= 4 else "находок")


# ------------------------------------------------------------------ HTTP

ROUTES = [
    ("GET", r"/api/cost-guard", "h_cost_guard_get"),
    ("PUT", r"/api/cost-guard", "h_cost_guard_put"),
]


class CostRoutes:
    """``GET/PUT /api/cost-guard?room=…`` — настройка лимита комнаты (волна 34, A2)."""

    def _cost_room(self, query, body):
        data = body if isinstance(body, dict) else {}
        room_id = str((data.get("room") if data else "") or (query.get("room") or [""])[0] or "").strip()
        if not room_id:
            raise ApiError(400, "Нужна комната: ?room=<id>", code="bad_request",
                           detail={"field": "room"})
        room = None
        try:
            room = self._room(room_id)
        except Exception:                    # noqa: BLE001 - комнаты нет: 404 по-русски
            room = None
        if not room:
            raise ApiError(404, "Комната не найдена", code="not_found", detail={"room": room_id})
        return room

    def h_cost_guard_get(self, query, body, *rest):
        room = self._cost_room(query, None)
        mod = self.mod("cost_guard")
        settings = mod.load_settings(self.cfg, room.get("id"))
        return 200, {"ok": True, "room": room.get("id"), "settings": settings,
                     "limits": mod.limits_of(settings),
                     "modes": [{"id": m, "label": mod.MODE_LABELS[m], "hint": mod.MODE_HINTS[m]}
                               for m in mod.MODES],
                     "snapshot": mod.health(self.cfg, room=room)}, {"Cache-Control": "no-store"}

    def h_cost_guard_put(self, query, body, *rest):
        room = self._cost_room(query, body)
        mod = self.mod("cost_guard")
        saved = mod.save_settings(self.cfg, room.get("id"), body or {})
        limits = mod.limits_of(saved)
        text = "Лимит стоимости: %s" % limits["mode_label"]
        if limits["card_usd"]:
            text += " · карточка %s" % mod.money(limits["card_usd"])
        if limits["task_usd"]:
            text += " · задача %s" % mod.money(limits["task_usd"])
        return 200, {"ok": True, "room": room.get("id"), "settings": saved,
                     "limits": limits, "message": text}, {"Cache-Control": "no-store"}


def install_cost_routes(app_cls, routes: list) -> None:
    """Подключить настройку лимита к ``App``: методы миксина + строки маршрутов."""
    import re as _re
    for name, value in vars(CostRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        setattr(app_cls, name, value)
    existing = {(method, pattern.pattern) for method, pattern, _handler in routes}
    for method, pattern, handler in ROUTES:
        if (method, pattern) in existing:
            continue
        routes.append((method, _re.compile(pattern), handler))


__all__ = ["MODES", "MODE_LABELS", "MODE_HINTS", "DEFAULT_MODE", "GROWTH_RATIO",
           "COST_TICK", "LEAD_QUESTION_MARK", "model_key", "same_name",
           "settings_path", "default_settings", "normalize_settings", "load_settings",
           "save_settings", "limits_of", "money", "session_spend", "cards_spend",
           "growth_findings", "over_limits", "stop_card", "tick", "tick_all",
           "cost_stopped", "remember_cost_stopped", "forget_cost_stopped", "resume_if_asked",
           "cost_failed", "stop_failures", "remember_cost_failed", "forget_cost_failed",
           "live_limits",
           "snapshot_path", "save_snapshot", "read_snapshot", "health", "diag_item",
           "ROUTES", "CostRoutes", "install_cost_routes"]
