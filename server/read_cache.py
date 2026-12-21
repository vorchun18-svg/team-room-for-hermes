"""Кэш чтения комнаты по ОТПЕЧАТКУ доски (W31-A1, дефекты 17 и 20).

Зачем: доска задач и список задач комнаты каждый раз заново собирают сводку и
пункты «ждёт вас» по всей задаче — на большой комнате это секунды, и человек
видит серые заглушки при каждом переключении. Правильный ответ — не таймаут, а
кэш, который отдаёт ПРЕЖНИЙ ответ, пока входы не изменились, и сам сбрасывается,
как только доска или файлы состояния комнаты поменялись.

Отпечаток (``fingerprint``) — это свёртка всего, из чего складывается ответ:

* доска: ``MAX(id)`` событий (кроме ``heartbeat``: он ничего не меняет на экране),
  комментариев и прогонов + содержимое карточек комнаты (статус, исполнитель,
  времена, переопределения модели, блокировка);
* файлы состояния комнаты (``data/state/<room>/``) — реестр задач, ответы,
  отметка принятия, связи подзадач — по ``mtime_ns`` и размеру;
* ``data/rooms.json`` — состав комнаты, руководитель, критик (могут меняться).

Чего отпечаток НЕ ловит — медленно меняющиеся источники в профилях агентов
(разрешения из ``state.db``). Для них есть потолок жизни записи
(``TTL_CEILING``): запись старше него не отдаётся, даже если отпечаток совпал.
Это компромисс назван осознанно: разрешение приходит в ту же карточку
комментарием/событием, то есть обычно попадает в отпечаток, а страховка не даёт
залипнуть счётчику «ждёт вас» дольше полуминуты.

Публичные функции::

    fingerprint(cfg, room, records=None, board=None) -> str
    lookup(kind, room_id, mark) -> dict | None
    store(kind, room_id, mark, payload) -> None
    invalidate(room_id=None) -> int
    stats() -> dict
"""
from __future__ import annotations

import hashlib
import json
import queue
import sqlite3
import threading
import time
from pathlib import Path

try:  # пакетный и «плоский» импорт
    from . import statefiles as _sf
except ImportError:  # pragma: no cover
    import statefiles as _sf        # type: ignore

#: Потолок жизни записи: страховка от источников, которых нет в отпечатке
#: (разрешения в профилях агентов). Не «кэш на 30 секунд», а предел: отпечаток
#: сбрасывает запись раньше.
TTL_CEILING = 30.0
#: Потолок для видов, чьи входы целиком в отпечатке доски/файлов (1.18.2):
#: «ждёт вас» по запросам комнаты, собранная деталь, расход по доске. Отпечаток
#: сбрасывает запись раньше, потолок лишь страхует от забытых источников.
TTL_LONG = 120.0
#: Максимум устаревания stale-while-revalidate: если отпечаток сменился, прошлый
#: ответ отдаётся мгновенно, а пересчёт идёт в одном фоновом потоке. Дольше 30 с
#: старый ответ не живёт даже при непрерывном шуме.
SWR_MAX_S = 30.0
#: Окно грубой гранулярности для ``state.db`` профилей Hermes: активные агенты
#: пишут туда постоянно, но чужой шум не должен сбрасывать кэш комнаты чаще
#: одного раза в окно. Внутри окна отпечаток не меняется.
STATE_DB_WINDOW_S = 20.0
#: Сколько ответов держим одновременно (комнаты, детали, расход — десятки записей)
MAX_ENTRIES = 64
#: События, которые не меняют ничего из показанного на доске/в «Сегодня».
#: ``model_override_set``/``reasoning_effort_set`` — служебный цикл сторожа
#: моделей: на живой доске он пишет их каждые 1–3 с, а ответ не меняется.
QUIET_EVENT_KINDS = ("heartbeat", "worker_bound", "model_override_set", "reasoning_effort_set")
#: Статусы, в которых модель карточки ничего не решает на экране: сторож может
#: переставлять override заблокированной карточке каждый тик — это шум.
_IDLE_CARD_STATUSES = frozenset({"blocked", "done", "archived", "failed", "cancelled"})
#: Колонки карточки, из которых складывается ответ (статус и модель важнее текста).
CARD_COLUMNS = ("id", "status", "assignee", "started_at", "completed_at",
                "model_override", "provider_override", "reasoning_effort",
                "block_kind", "consecutive_failures", "current_run_id", "session_id",
                # 1.18.2: смена названия/ошибки/приоритета/навыков меняет страницу
                # задачи без нового события — они входят в отпечаток.
                "title", "last_failure_error", "priority", "skills", "scheduled_until",
                "created_at")

_STORE: dict = {}
_LOCK = threading.Lock()
_CONNS = threading.local()
_STATS = {"hits": 0, "misses": 0, "stores": 0, "invalidations": 0, "errors": 0,
          "stale_hits": 0, "refreshes": 0}
#: Один фоновый поток пересчёта (без накладки: задачи выполняются по очереди,
#: одинаковый ключ не ставится в очередь дважды).
_QUEUE: "queue.Queue" = queue.Queue()
_PENDING: set = set()
_EPOCH = 0
_IDLE = threading.Condition(_LOCK)
_WORKER = None
_WORKER_LOCK = threading.Lock()


# ---------------------------------------------------------------- отпечаток
def _board_conn(cfg, board: str):
    """Открытое read-only соединение с доской (на поток); None — базы нет."""
    try:
        db = Path(cfg.kanban_db(board))
    except Exception:                       # noqa: BLE001 - конфиг без доски
        return None
    name = str(db)
    cache = getattr(_CONNS, "by_path", None)
    if not isinstance(cache, dict):
        cache = {}
        _CONNS.by_path = cache
    con = cache.get(name)
    if con is not None:
        return con
    if not db.is_file():
        return None
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db.resolve().as_posix(),
                              uri=True, timeout=2, check_same_thread=False)
        con.row_factory = sqlite3.Row
        con.isolation_level = None
        con.execute("PRAGMA query_only=ON")
    except sqlite3.Error:
        return None
    if len(cache) >= 8:
        for key in [k for k in cache if k != name][:4]:
            try:
                cache.pop(key).close()
            except Exception:               # noqa: BLE001
                cache.pop(key, None)
    cache[name] = con
    return con


def _quiet_ids_sql(column: str) -> str:
    return ("SELECT COALESCE(MAX(%s), 0) FROM task_events WHERE kind NOT IN (%s)"
            % (column, ", ".join("'%s'" % k for k in QUIET_EVENT_KINDS)))


def board_mark(cfg, board: str, card_ids=None, tenant: str | None = None) -> dict:
    """``{events, comments, runs, cards}`` — «дыхание» доски, без содержимого текстов.

    ``events`` — последнее событие, которое МЕНЯЕТ экран (heartbeat и привязка
    воркера пропускаются: они случаются каждые полминуты и не меняют ни статус,
    ни число пунктов). ``cards`` — свёртка карточек комнаты: статус и
    переопределения меняются без нового события (например, `set-model`).
    1.18.2: в свёртку входят ВСЕ карточки комнаты (``tenant``) и связанные
    ``card_ids`` — смена статуса подзадачи или дерева тоже меняет ответ.
    """
    mark = {"events": 0, "comments": 0, "runs": 0, "cards": ""}
    con = _board_conn(cfg, board)
    if con is None:
        return mark
    try:
        row = con.execute(
            "SELECT (%s), (SELECT COALESCE(MAX(id), 0) FROM task_comments), "
            "(SELECT COALESCE(MAX(id), 0) FROM task_runs)" % _quiet_ids_sql("id")).fetchone()
        mark["events"], mark["comments"], mark["runs"] = (int(row[0] or 0), int(row[1] or 0),
                                                          int(row[2] or 0))
    except sqlite3.Error:
        _STATS["errors"] += 1
        return mark
    ids = sorted({str(c) for c in (card_ids or []) if c})
    rows = []
    try:
        have = _task_columns(con)
        if not have:
            return mark
        cols = [c for c in CARD_COLUMNS if c in have]
        select = ", ".join(cols)
        tenant = str(tenant or "")
        if tenant and "tenant" in have:
            rows.extend(con.execute(
                "SELECT %s FROM tasks WHERE tenant = ? ORDER BY id" % select,
                (tenant,)).fetchall())
        for start in range(0, len(ids), 400):       # SQLite: не больше ~999 параметров
            chunk = ids[start:start + 400]
            marks = ", ".join("?" for _ in chunk)
            if tenant and "tenant" in have:
                rows.extend(con.execute(
                    "SELECT %s FROM tasks WHERE id IN (%s) AND COALESCE(tenant, '') != ?"
                    % (select, marks), tuple(chunk) + (tenant,)).fetchall())
            else:
                rows.extend(con.execute(
                    "SELECT %s FROM tasks WHERE id IN (%s)" % (select, marks),
                    tuple(chunk)).fetchall())
    except sqlite3.Error:
        _STATS["errors"] += 1
        return mark
    rows.sort(key=lambda r: str(r[0]))
    status_at = cols.index("status") if "status" in cols else -1
    model_at = [cols.index(c) for c in ("model_override", "provider_override",
                                        "reasoning_effort") if c in cols]
    packed = []
    for row in rows:
        values = list(row)
        # У заблокированной/завершённой карточки модель на экран не влияет,
        # а сторож моделей может переставлять её каждый тик (шум живой доски).
        if status_at >= 0 and str(values[status_at] or "") in _IDLE_CARD_STATUSES:
            for index in model_at:
                values[index] = ""
        packed.append(values)
    mark["cards"] = hashlib.sha1(
        json.dumps(packed, ensure_ascii=False, sort_keys=True, default=str)
        .encode("utf-8")).hexdigest()[:16]
    return mark


def _task_columns(con) -> set:
    """Колонки таблицы ``tasks`` (один PRAGMA на соединение; схема не меняется)."""
    cached = getattr(con, "_read_cache_cols", None)
    if isinstance(cached, set) and cached:
        return cached
    try:
        cols = {str(r[1]) for r in con.execute("PRAGMA table_info(tasks)").fetchall()}
    except sqlite3.Error:
        return set()
    try:
        con._read_cache_cols = cols
    except Exception:                               # noqa: BLE001 - sqlite3.Connection без атрибутов
        pass
    return cols


#: Файлы, которые живой сторож/агенты переписывают каждый тик, а на ответ
#: закэшированных маршрутов они не влияют: журналы, снимки привратника,
#: состояния сторожа. Раньше часть из них учитывалась по размеру, но размер
#: растёт — отпечаток менялся на каждом GET (замер 20.12: 1,2–11 с на боевом).
_NOISE_FILES = frozenset({"journal.jsonl", "autonomy-journal.jsonl", "question_gate.json",
                          "question_gate_log.jsonl", "model_guard.json",
                          "worklog_digest.json", "supervision.json", "model_fixups.json"})
_NOISE_DIRS = frozenset({"watchdog"})


def _importance_sig(path: Path) -> str:
    """Смысловая свёртка ``importance.json`` без служебных отметок времени.

    Решения и «пересмотреть» меняют ответ; ``updated_at`` и ``queue.at`` —
    нет (живой сервер переписывает файл на чтении, а смысл тот же).
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return ""
        data.pop("updated_at", None)
        requests = data.get("requests")
        if isinstance(requests, dict):
            for req in requests.values():
                if isinstance(req, dict) and isinstance(req.get("queue"), dict):
                    req["queue"] = {k: v for k, v in req["queue"].items() if k != "at"}
        raw = json.dumps(data, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
    except Exception:                       # noqa: BLE001 - битый файл не валит чтение
        return ""


def _profiles_mark(cfg, room, card_ids=None, con=None) -> list:
    """Грубая метка ``state.db`` профилей комнаты: ``[(имя, окно)]``.

    Активные агенты пишут в ``state.db`` постоянно (чужие сессии тоже), поэтому
    в отпечаток идёт не mtime и не размер, а номер окна ``STATE_DB_WINDOW_S``:
    шум внутри окна кэш не сбрасывает, а реальное изменение подхватывается не
    позже чем через окно (и не позже ``TTL_CEILING``). Берутся только профили
    комнаты (руководитель, критик, участники, исполнители её карточек) и
    ``default``.
    """
    room = room if isinstance(room, dict) else {}
    if getattr(cfg, "sandbox", False):
        home = Path(getattr(cfg, "data_dir", "") or ".") / "hermes-home"
    else:
        home = Path(getattr(cfg, "hermes_home", "") or "")
    if not str(home) or not home.is_dir():
        return []
    names: set = set()
    for key in ("orchestrator", "critic"):
        value = str(room.get(key) or "").strip()
        if value:
            names.add(value)
    for member in room.get("members") or []:
        if isinstance(member, dict) and member.get("profile"):
            names.add(str(member["profile"]))
    try:
        if con is not None:
            tenant = str(room.get("tenant") or ("room:%s" % room.get("id")
                                               if room.get("id") else ""))
            if tenant:
                for row in con.execute(
                        "SELECT DISTINCT assignee FROM tasks WHERE tenant = ? "
                        "AND COALESCE(assignee, '') != ''", (tenant,)).fetchall():
                    names.add(str(row[0] or "").strip())
            ids = sorted({str(c) for c in (card_ids or []) if c})
            for start in range(0, len(ids), 400):
                chunk = ids[start:start + 400]
                marks = ", ".join("?" for _ in chunk)
                for row in con.execute(
                        "SELECT DISTINCT assignee FROM tasks WHERE id IN (%s) "
                        "AND COALESCE(assignee, '') != ''" % marks, tuple(chunk)).fetchall():
                    names.add(str(row[0] or "").strip())
    except sqlite3.Error:
        pass
    names.discard("")
    if not names:
        names.add("default")
    out: list = []
    for name in sorted(names):
        path = (home / "state.db") if name == "default" else (
            home / "profiles" / name / "state.db")
        try:
            info = path.stat()
        except OSError:
            continue
        out.append((name, int(info.st_mtime // STATE_DB_WINDOW_S)))
    return out


def _files_mark(cfg, room_id: str) -> list:
    """``[(имя, mtime_ns, размер)]`` по файлам состояния комнаты — без чтения тел."""
    out: list = []
    base = Path(getattr(cfg, "data_dir", "") or ".")
    root = Path(getattr(cfg, "state_dir", base / "state")) / str(room_id)
    try:
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            # Журналы и служебные снимки сторожа — не входы ответа и меняются
            # каждый тик живой системы; в отпечаток не идут вовсе.
            if rel in _NOISE_FILES or rel.split("/", 1)[0] in _NOISE_DIRS:
                continue
            try:
                info = path.stat()
            except OSError:
                continue
            if rel == "importance.json":
                sig = _importance_sig(path)
                if sig:
                    out.append((rel, 0, sig))
                    continue
            out.append((rel, info.st_mtime_ns, info.st_size))
    except OSError:
        pass
    rooms = base / "rooms.json"
    try:
        info = rooms.stat()
        out.append(("rooms.json", info.st_mtime_ns, info.st_size))
    except OSError:
        pass
    return out


def fingerprint(cfg, room, records=None, board: str | None = None) -> str:
    """Отпечаток входов ответа: доска + файлы состояния комнаты + состав комнаты."""
    room = room if isinstance(room, dict) else {}
    room_id = str(room.get("id") or "")
    board = board or str(room.get("board") or "")
    tenant = str(room.get("tenant") or ("room:%s" % room_id if room_id else ""))
    card_ids = [str((rec or {}).get("root_id") or "") for rec in (records or [])
                if isinstance(rec, dict)]
    for rec in records or []:
        for extra in (rec or {}).get("extra_cards") or []:
            if isinstance(extra, dict) and extra.get("id"):
                card_ids.append(str(extra["id"]))
    payload = {
        "board": board,
        "mark": board_mark(cfg, board, card_ids, tenant=tenant),
        "files": _files_mark(cfg, room_id),
        "profiles": _profiles_mark(cfg, room, card_ids, _board_conn(cfg, board)),
        "room": [str(room.get("title") or ""), str(room.get("orchestrator") or ""),
                 str(room.get("critic") or ""), str(room.get("tenant") or ""),
                 len(room.get("members") or []),
                 # 1.18.2: настройки комнаты, влияющие на страницу (модели/критик/доверие)
                 hashlib.sha1(json.dumps(
                     [room.get("agent_models"), room.get("critic_mode"), room.get("critic_pass"),
                      room.get("max_rounds"), room.get("decision_trust"),
                      room.get("routine_model"), [m.get("profile") for m in (room.get("members") or [])
                                                   if isinstance(m, dict)]],
                     ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:12]],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- хранилище
def lookup(kind: str, room_id: str, mark: str, ttl: float | None = None):
    """Готовый ответ, если отпечаток совпал и запись не старше ``ttl``/``TTL_CEILING``.

    ``ttl`` — свой потолок для видов, чьи входы целиком входят в отпечаток
    (например, ``today_waiting``); по умолчанию общий ``TTL_CEILING``.
    """
    key = (str(kind), str(room_id))
    with _LOCK:
        hit = _STORE.get(key)
    if not hit:
        _STATS["misses"] += 1
        return None
    at, seen, payload = hit
    ceiling = TTL_CEILING if ttl is None else float(ttl)
    if seen != mark or time.time() - float(at) > ceiling:
        _STATS["misses"] += 1
        return None
    _STATS["hits"] += 1
    return payload


def epoch() -> int:
    """Номер поколения кэша: растёт на каждом ``invalidate`` (для фоновых задач)."""
    with _LOCK:
        return _EPOCH


def bump_epoch() -> int:
    """Запретить фоновым задачам запись, не сбрасывая готовые ответы (seen)."""
    global _EPOCH
    with _LOCK:
        _EPOCH += 1
        return _EPOCH


def lookup_stale(kind: str, room_id: str, max_age: float | None = None):
    """Прошлый ответ под ЛЮБЫМ отпечатком, если он не старше ``max_age``.

    Для stale-while-revalidate: отпечаток уже сменился, но показать прежний
    ответ мгновенно и пересчитать в фоне честнее, чем держать человека на
    секундах. Потолок (по умолчанию ``SWR_MAX_S`` = 30 с) не даёт залипнуть.
    """
    key = (str(kind), str(room_id))
    with _LOCK:
        hit = _STORE.get(key)
    if not hit:
        return None
    at, _seen, payload = hit
    limit = SWR_MAX_S if max_age is None else float(max_age)
    if time.time() - float(at) > limit:
        return None
    _STATS["stale_hits"] += 1
    return payload


def _worker_loop() -> None:              # pragma: no cover - фоновый поток
    global _WORKER
    while True:
        key, fn, started_epoch = _QUEUE.get()
        try:
            if started_epoch == epoch():
                fn()
        except Exception:                # noqa: BLE001 - фоновый пересчёт не роняет сервер
            _STATS["errors"] += 1
        finally:
            with _IDLE:
                _PENDING.discard(key)
                if not _PENDING:
                    _IDLE.notify_all()


def schedule(key: str, fn) -> bool:
    """Поставить фоновый пересчёт по ключу (один поток, без накладки).

    Одинаковый ключ в очереди не дублируется; если с момента постановки кэш
    сбросили действием (``invalidate``), задача пропускается — старый ответ не
    должен вернуться в кэш после действия пользователя.
    """
    global _WORKER
    key = str(key)
    with _LOCK:
        if key in _PENDING:
            return False
        _PENDING.add(key)
        started_epoch = _EPOCH
    _QUEUE.put((key, fn, started_epoch))
    _STATS["refreshes"] += 1
    with _WORKER_LOCK:
        if _WORKER is None or not _WORKER.is_alive():
            _WORKER = threading.Thread(target=_worker_loop, name="read-cache-revalidate",
                                       daemon=True)
            _WORKER.start()
    return True


def wait_idle(timeout: float = 5.0) -> bool:
    """Дождаться конца фоновых пересчётов (тесты, аккуратное завершение)."""
    deadline = time.time() + float(timeout)
    with _LOCK:
        while _PENDING:
            left = deadline - time.time()
            if left <= 0:
                return False
            _IDLE.wait(left)
        return True


def store(kind: str, room_id: str, mark: str, payload, epoch: int | None = None) -> None:
    """Положить готовый ответ под отпечаток (старые записи вытесняются)."""
    key = (str(kind), str(room_id))
    with _LOCK:
        if epoch is not None and int(epoch) != _EPOCH:
            return
        while len(_STORE) >= MAX_ENTRIES and key not in _STORE:
            try:
                _STORE.pop(next(iter(_STORE)))
            except (StopIteration, KeyError):   # pragma: no cover - гонка потоков
                break
        _STORE[key] = (time.time(), str(mark), payload)
    _STATS["stores"] += 1


def invalidate(room_id: str | None = None) -> int:
    """Сбросить кэш комнаты (или весь) и запретить фоновым задачам запись."""
    global _EPOCH
    with _LOCK:
        _EPOCH += 1
        if room_id is None:
            count = len(_STORE)
            _STORE.clear()
        else:
            count = 0
            for key in [k for k in _STORE if k[1] == str(room_id)]:
                _STORE.pop(key, None)
                count += 1
    _STATS["invalidations"] += count
    return count


def stats() -> dict:
    """Счётчики кэша для отчёта и `/api/health`."""
    with _LOCK:
        size = len(_STORE)
        pending = len(_PENDING)
    return dict(_STATS, size=size, pending=pending, ttl_ceiling=TTL_CEILING,
                ttl_long=TTL_LONG, swr_max_s=SWR_MAX_S,
                state_db_window_s=STATE_DB_WINDOW_S, max_entries=MAX_ENTRIES)


__all__ = ["TTL_CEILING", "TTL_LONG", "SWR_MAX_S", "STATE_DB_WINDOW_S", "MAX_ENTRIES",
           "QUIET_EVENT_KINDS", "fingerprint", "board_mark",
           "lookup", "lookup_stale", "store", "invalidate", "epoch", "bump_epoch",
           "schedule", "wait_idle", "stats"]
