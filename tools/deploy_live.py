# -*- coding: utf-8 -*-
"""Безопасный перенос «Комнаты команды» на боевой: тишина, бэкап, эталон, сверка, откат.

Режимы (ровно один; без режима — безопасный пробный прогон, ничего не меняет):

    python tools/deploy_live.py --check-quiet --db C:/.../kanban.db
    python tools/deploy_live.py --dry-run --live-root <боевое дерево> \\
        --build-root <дерево сборки>/dist/team-room-<версия>
    python tools/deploy_live.py --deploy --live-root ... --build-root ...

Правила, ради которых всё написано:

* боевой сервер останавливается ТОЛЬКО через `tools/stop_team_room.py` (PID из
  pid-файла) и поднимается ТОЛЬКО через `tools/team_room_guard.py`;
* `taskkill` напрямую не вызывается, `config.yaml`, профили Hermes и данные
  пользователя не правятся; в боевое дерево копируются ровно файлы сборки;
* эталон снимается ДО остановки, после запуска он сверяется: ухудшение статуса
  решения человека (принято/отклонено → предложено) или любой ответ 5xx —
  автоматический откат кода из бэкапа с записью причины;
* «тихо» — подряд N минут (по умолчанию 10) нет карточек `running`/`ready`/`triage`,
  нет `todo` с исполнителем и готовыми родителями (это фактически `ready`), нет
  живых воркеров (`task_runs.ended_at IS NULL`) и нет карточек, которые трогали
  меньше `--recent-minutes` минут назад; состояние между вызовами —
  `<данные>/state/deploy-quiet.json` (НЕ рядом с доской Hermes);
* по умолчанию боевой режим не работает: нужен `--deploy` и ЯВНЫЕ `--live-root`
  и `--build-root`; рабочая копия разработки боевой не считается;
* двойной запуск запрещён: `<данные>/state/deploy.lock` с PID живого процесса
  (блокировка мёртвого PID снимается сама, пустой файл — через 2 минуты).

Коды возврата: 0 — успех/«тихо»; 1 — ошибка или «тихо, но ещё не долго»;
2 — «не тихо»; 3 — отказ до изменений; 4 — откат выполнен; 5 — авария;
6 — `--wait-quiet` не дождался тишины за `--max-wait-min` (ничего не менялось).

    python -m unittest tests.test_w34_deploy -v
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PORT = 8777
JOURNAL_SUBDIR = Path("Projects/Developer/Team-Room")
QUIET_MINUTES = 10
#: Свежая карточка (трогали меньше N минут назад) — тоже работа: она может разбудить родителя.
RECENT_MINUTES = 5.0
#: Сколько ждать «тихо» в режиме --wait-quiet, если --max-wait-min не задан.
MAX_WAIT_MINUTES = 60.0
POLL_SECONDS = 15.0
LOCK_NAME = "deploy.lock"
#: --wait-quiet не дождался тишины (ничего не менялось).
RC_WAIT_TIMEOUT = 6
GUARD_WAIT_S = 120
HEALTH_TIMEOUT_S = 5.0
#: 1.18.2: порог скорости /api/today после запуска. Первый GET — прогрев (после
#: перезапуска сервер собирает ответ с нуля), в замер идёт тёплый ответ; один
#: повтор после паузы, чтобы разовый шум на машине не откатывал перенос.
TODAY_WARM_LIMIT_S = 2.5
TODAY_PROBE_TIMEOUT_S = 20.0
TODAY_RETRY_PAUSE_S = 1.0
#: 1.18.3: после перезапуска сервер может собирать первые ответы с нуля (холодный
#: старт + кеши деталей). Греем до трёх запросов подряд; как только ответ уложился
#: в порог, прогрев прекращаем. Затем два измерения — порог проверяем по лучшему
#: из последних двух: одиночный шумный замер не повод откатывать перенос, а
#: настоящие 3 с не проходят (оба замера медленные → провал с объяснением).
TODAY_WARMUP_MAX = 3
TODAY_MEASURE_COUNT = 2
#: Обходы, которые не считаются файлами сборки и не копируются на боевой.
IGNORE_PARTS = {"__pycache__", ".git", "node_modules", ".pytest_cache", ".mypy_cache",
                "data", "logs", ".venv", "venv"}
#: Маршруты проверки после запуска (19 штук; часть — с id комнаты/задачи).
FIXED_ROUTES = (
    "/api/health",
    "/api/rooms",
    "/api/rooms/summary",
    "/api/config",
    "/api/profiles",
    "/api/today",
    "/api/dispatcher/preview",
    "/api/health/integrations",
    "/api/search?q=a",
    "/api/logs",
)
ROOM_ROUTES = (
    "/api/rooms/{room}",
    "/api/rooms/{room}/requests",
    "/api/rooms/{room}/backlog",
    "/api/rooms/{room}/team",
    "/api/rooms/{room}/roadmap",
    "/api/rooms/{room}/journal",
)
REQUEST_ROUTES = (
    "/api/requests/{rid}",
    "/api/requests/{rid}/spec",
    "/api/requests/{rid}/map",
)
#: Порядок статусов решения: чем больше, тем «человечнее» решение. Понижение — ухудшение.
DECISION_RANK = {"accepted": 4, "rejected": 4, "dismissed": 4, "superseded": 4,
                 "discuss": 2, "proposed": 1}


# ─────────────────────────────────────────────────────────── мелкие помощники
def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def read_json(path: Path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, (dict, list)) else default
    except (OSError, ValueError):
        return default


def write_json(path: Path, payload) -> None:
    """Атомарная запись: недописанный файл состояния не должен путать следующий вызов."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-%d" % os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def dir_size(path: Path) -> int:
    total = 0
    for base, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(base, name))
            except OSError:
                pass
    return total


def human_mb(value: int) -> str:
    return "%.1f МБ" % (value / 1048576.0)


def under(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def data_dir_for(live: Path | None, explicit: str | Path | None) -> Path | None:
    """Каталог данных приложения: `<live>/data`, если не задан явно.

    Без боевого дерева годится только дерево, из которого запущен скрипт (там
    лежит `data/run/`), — иначе не угадываем: состояние «тихо» некуда писать.
    """
    if explicit:
        return Path(explicit).expanduser()
    if live:
        return Path(live).expanduser() / "data"
    candidate = ROOT / "data"
    if (candidate / "run").is_dir() or (ROOT / "server" / "app.py").is_file():
        return candidate
    return None


def quiet_state_path(data_dir: Path | None, state_file: str | Path | None) -> Path | None:
    """Файл состояния «тихо»: `<данные>/state/deploy-quiet.json`, не рядом с доской."""
    if state_file:
        return Path(state_file).expanduser()
    if data_dir:
        return Path(data_dir) / "state" / "deploy-quiet.json"
    return None


def pid_alive(pid: int) -> bool:
    """Живой ли процесс. На Windows os.kill(pid, 0) убивает — только OpenProcess."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_ulong(0)
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


class DeployLock:
    """Файл-блокировка с PID: два переноса одновременно невозможны.

    Устаревшая блокировка (PID мёртв или файл старше `LOCK_STALE_HOURS`) снимается.
    """

    def __init__(self, path: Path | None, mode: str):
        self.path = Path(path) if path else None
        self.mode = mode
        self.taken = False

    def acquire(self) -> dict:
        if not self.path:
            return {"ok": False, "reason": "не знаю каталог данных — блокировку негде взять"}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {"ok": False, "reason": "каталог для блокировки не создан: %s" % exc}
        payload = {"pid": os.getpid(), "mode": self.mode, "at": now_iso(),
                   "host": socket.gethostname()}
        for _attempt in (1, 2):
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                info = read_json(self.path, {}) or {}
                if not isinstance(info, dict):
                    info = {}
                try:
                    age_s = time.time() - self.path.stat().st_mtime
                except OSError:
                    age_s = 0.0
                try:
                    other = int(info.get("pid") or 0)
                except (TypeError, ValueError):
                    other = 0
                alive = bool(other) and pid_alive(other)
                # Живой PID — блокировка настоящая. Пустой файл (процесс только что
                # создал его и ещё не записал) — короткая пауза. Мёртвый PID — снимаем.
                if alive or (other <= 0 and age_s < 120.0):
                    return {"ok": False, "reason": "уже идёт перенос (PID %s, %s, %s)"
                            % (other or "?", info.get("at") or "?", self.path)}
                try:
                    self.path.unlink()
                except OSError as exc:
                    return {"ok": False, "reason": "устаревшая блокировка не снята: %s" % exc}
                continue
            except OSError as exc:
                return {"ok": False, "reason": "блокировка не создана: %s" % exc}
            try:
                os.write(fd, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            finally:
                os.close(fd)
            self.taken = True
            return {"ok": True, "path": str(self.path)}
        return {"ok": False, "reason": "блокировка не взята: %s" % self.path}

    def release(self) -> None:
        if not self.taken or not self.path:
            return
        info = read_json(self.path, {}) or {}
        if not isinstance(info, dict):
            info = {}
        try:
            other = int(info.get("pid") or 0)
        except (TypeError, ValueError):
            other = 0
        if other not in (0, os.getpid()):
            return
        try:
            self.path.unlink()
        except OSError:
            pass
        self.taken = False


def hermes_root(live: Path) -> Path | None:
    """Корень установки Hermes (папка с именем `Hermes` выше боевого дерева)."""
    for candidate in [live] + list(live.parents):
        if candidate.name.lower() == "hermes":
            return candidate
    return None


def default_backup_root(live: Path) -> Path:
    """Куда класть бэкап: `<корень Hermes>/Backups`, иначе рядом с боевым деревом."""
    root = hermes_root(live)
    return (root / "Backups") if root else (live.parent / "Backups")


def default_vault_dir(live: Path) -> Path | None:
    root = hermes_root(live)
    return (root / "Vault") if root else None


#: Локальные проверки идут НАПРЯМУЮ: если в системе включён прокси, urllib
#: по реестру заворачивает в него и http://127.0.0.1 — перенос падал бы на
#: «сервер не отвечает», хотя сервер работает. Общий помощник — tools/local_http.py
#: (Д86): один opener на все инструменты, без дублей.
# Крон запускает сторожа через обёртку (runpy.run_path): папки скрипта в путях
# импорта там НЕТ — добавляем сами, иначе «No module named local_http».
_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
from local_http import OPENER as LOCAL_OPENER  # noqa: E402


def http_get(port: int, path: str, timeout: float = HEALTH_TIMEOUT_S):
    """(код, данные) без падения на 4xx/5xx: код нужен для проверки «без 5xx»."""
    url = "http://127.0.0.1:%d%s" % (port, path)
    try:
        with LOCAL_OPENER.open(url, timeout=timeout) as response:
            raw = response.read(4 * 1024 * 1024)
            status = int(getattr(response, "status", 200) or 200)
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(65536)
        except Exception:  # noqa: BLE001
            raw = b""
        status = int(exc.code or 0)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return 0, {"error": str(exc)}
    text = raw.decode("utf-8", "replace")
    try:
        return status, json.loads(text) if text.strip() else {}
    except ValueError:
        return status, {"text": text[:400]}


def port_open(port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def health(port: int) -> dict:
    status, data = http_get(port, "/api/health", timeout=4.0)
    if status != 200 or not isinstance(data, dict):
        return {}
    app = data.get("app") if isinstance(data.get("app"), dict) else {}
    if str(app.get("name") or "") != "team-room":
        return {}
    return data


def health_version(port: int) -> str:
    data = health(port)
    app = data.get("app") if isinstance(data.get("app"), dict) else {}
    return str(app.get("version") or "")


# ─────────────────────────────────────────────────────────────── 1. «тихо»
def sqlite_ro(path: Path):
    """Только чтение: боевая доска не открывается на запись ни при каких условиях."""
    uri = "file:%s?mode=ro" % path.resolve().as_posix()
    conn = sqlite3.connect(uri, uri=True, timeout=3.0)
    conn.row_factory = sqlite3.Row
    return conn


def db_path_from_health(port: int) -> str:
    data = health(port)
    engine = data.get("engine") if isinstance(data.get("engine"), dict) else {}
    return str(engine.get("db") or "")


def guess_db(data_dir: Path) -> Path | None:
    for name in ("kanban.db", "board.db", "team.db"):
        candidate = data_dir / name
        if candidate.is_file():
            return candidate
    try:
        for candidate in sorted(data_dir.glob("*.db")):
            return candidate
    except OSError:
        pass
    return None


def board_db(kanban_home: str | Path, board: str) -> Path:
    """Путь к доске по правилу config.kanban_db: `default` — корень, остальные — boards/<имя>."""
    home = Path(kanban_home)
    if board in ("", "default"):
        return home / "kanban.db"
    return home / "kanban" / "boards" / str(board) / "kanban.db"


def all_board_dbs(port: int, db_hint: str | Path | None) -> list[Path]:
    """Все доски, которые могут держать карточки комнат: своя + доски комнат.

    Комнаты могут жить на разных досках; «тихо» проверяется по каждой, иначе
    карточка `running` в соседней комнате осталась бы незамеченной.
    """
    found: list[Path] = []
    if db_hint:
        found.append(Path(db_hint))
    data = health(port)
    engine = data.get("engine") if isinstance(data.get("engine"), dict) else {}
    health_db = str(engine.get("db") or "")
    if health_db:
        found.append(Path(health_db))
    kanban_home = str(engine.get("kanban_home") or "")
    status, rooms = http_get(port, "/api/rooms?include_archived=1")
    if status == 200 and isinstance(rooms, dict) and kanban_home:
        for room in rooms.get("rooms") or []:
            if not isinstance(room, dict):
                continue
            board = str(room.get("board") or "")
            if not board:
                continue
            candidate = board_db(kanban_home, board)
            if candidate.is_file():
                found.append(candidate)
    out, seen = [], set()
    for path in found:
        try:
            key = str(path.resolve()).lower()
        except OSError:
            key = str(path).lower()
        if key not in seen and path.is_file():
            seen.add(key)
            out.append(path)
    return out


def table_columns(conn, table: str) -> set:
    try:
        return {str(row[1]) for row in conn.execute("PRAGMA table_info(%s)" % table)}
    except sqlite3.Error:
        return set()


def epoch_seconds(value) -> float:
    """Время из БД: секунды, иногда строка `|179314831561` или миллисекунды — не падать."""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        ts = float(value)
    else:
        text = str(value).strip()
        try:
            ts = float(text)
        except ValueError:
            digits = "".join(ch for ch in text if ch.isdigit())
            try:
                ts = float(digits)
            except ValueError:
                return 0.0
    if ts > 1e11:  # миллисекунды (в т.ч. битые значения вида |179618739278)
        ts /= 1000.0
    return ts


def quiet_counts(db: Path, stale_after_s: float, recent_after_s: float = 0.0,
                 now: float | None = None) -> dict:
    """Счётчики «работы сейчас»: карточки, которые уже идут или вот-вот начнутся.

    * `running`/`ready` — по ТЗ волны 34;
    * `triage` — авто-декомпозиция в Hermes тратит деньги и запускает агентов;
    * `todo_ready` — `todo` с исполнителем и закрытыми родителями диспетчер
      поднимет в `ready` (правило движка), считать неактивным нельзя;
    * `recent` — карточку трогали меньше N минут назад: завершение ребёнка
      может разбудить родителя, поэтому это тоже работа.
    """
    now = time.time() if now is None else float(now)
    conn = sqlite_ro(db)
    try:
        rows = conn.execute("SELECT lower(status), COUNT(*) FROM tasks GROUP BY 1").fetchall()
        by_status = {str(row[0]): int(row[1]) for row in rows}
        running = by_status.get("running", 0)
        ready = by_status.get("ready", 0)
        triage = by_status.get("triage", 0)
        columns = table_columns(conn, "tasks")
        has_links = bool(table_columns(conn, "task_links"))
        todo_ready = 0
        if "assignee" in columns:
            if has_links:
                todo_ready = int(conn.execute(
                    "SELECT COUNT(*) FROM tasks t WHERE lower(t.status)='todo' "
                    "AND COALESCE(TRIM(t.assignee), '') <> '' AND NOT EXISTS ("
                    " SELECT 1 FROM task_links l LEFT JOIN tasks p ON p.id = l.parent_id"
                    " WHERE l.child_id = t.id AND (p.id IS NULL OR "
                    " lower(COALESCE(p.status,'')) NOT IN ('done','archived')))"
                ).fetchone()[0])
            else:
                todo_ready = int(conn.execute(
                    "SELECT COUNT(*) FROM tasks WHERE lower(status)='todo' "
                    "AND COALESCE(TRIM(assignee), '') <> ''").fetchone()[0])
        recent = 0
        time_columns = [name for name in ("created_at", "started_at", "completed_at",
                                          "worker_started_at", "last_heartbeat_at")
                        if name in columns]
        if recent_after_s > 0 and time_columns:
            cutoff = now - float(recent_after_s)
            rows = conn.execute("SELECT status, %s FROM tasks" % ",".join(time_columns)).fetchall()
            for row in rows:
                if str(row[0] or "").strip().lower() == "archived":
                    continue
                last = max((epoch_seconds(value) for value in row[1:]), default=0.0)
                if last >= cutoff:
                    recent += 1
        cards = running + ready + triage + todo_ready
        open_runs = conn.execute("SELECT COUNT(*) FROM task_runs WHERE ended_at IS NULL").fetchone()[0]
        cutoff = now - float(stale_after_s)
        live_runs = conn.execute(
            "SELECT COUNT(*) FROM task_runs WHERE ended_at IS NULL AND "
            "(started_at IS NULL OR started_at >= ?)", (cutoff,)).fetchone()[0]
        total = sum(by_status.values())
    finally:
        conn.close()
    return {"running": int(running), "ready": int(ready), "triage": int(triage),
            "todo_ready": int(todo_ready), "recent": int(recent), "cards": int(cards),
            "live_runs": int(live_runs), "open_runs": int(open_runs),
            "stale_runs": int(open_runs) - int(live_runs), "tasks_total": int(total)}


QUIET_BUSY = "busy"
QUIET_STARTED = "started"
QUIET_CONFIRMED = "confirmed"
QUIET_UNKNOWN = "unknown"


def check_quiet(port: int, db: str = "", state_path: Path | None = None,
                minutes: float = QUIET_MINUTES, stale_after_s: float = 12 * 3600,
                write: bool = True, now: float | None = None,
                dbs: list | None = None, data_dir: Path | None = None,
                recent_minutes: float = RECENT_MINUTES, waiting: bool = False) -> dict:
    """Проверка «тихо» с памятью между вызовами.

    `dbs` — все доски комнат (по умолчанию одна: `db` или доска из `/api/health`).
    Возвращает `{state, quiet_now, since, quiet_seconds, needed_seconds, counts, ...}`.
    Состояние — `<данные>/state/deploy-quiet.json` (не рядом с доской Hermes);
    смена досок/порта начинает отсчёт заново. Без каталога данных состояние не
    пишется — об этом честно говорит `state_note`.
    """
    now = time.time() if now is None else float(now)
    needed = max(0.0, float(minutes) * 60.0)
    recent_s = max(0.0, float(recent_minutes)) * 60.0
    candidates = [Path(item) for item in (dbs or []) if str(item).strip()]
    if not candidates and db:
        candidates = [Path(db)]
    if not candidates:
        found = db_path_from_health(port)
        candidates = [Path(found)] if found else []
    paths = [path for path in candidates if path.is_file()]
    if not paths:
        shown = ", ".join(str(path) for path in candidates) or "путь не указан"
        return {"state": QUIET_UNKNOWN, "ok": False, "quiet_now": False,
                "reason": "доска не найдена: %s" % shown,
                "counts": {}, "since": None, "quiet_seconds": 0.0,
                "needed_seconds": needed, "db": shown, "boards": []}
    totals = {"running": 0, "ready": 0, "triage": 0, "todo_ready": 0, "recent": 0,
              "cards": 0, "live_runs": 0, "open_runs": 0, "stale_runs": 0,
              "tasks_total": 0}
    boards = []
    try:
        for path in paths:
            counts = quiet_counts(path, stale_after_s, recent_after_s=recent_s, now=now)
            boards.append({"db": str(path), "counts": counts})
            for key in totals:
                totals[key] += int(counts.get(key) or 0)
    except (sqlite3.Error, OSError) as exc:
        return {"state": QUIET_UNKNOWN, "ok": False, "quiet_now": False,
                "reason": "доска не читается: %s" % str(exc)[:200],
                "counts": {}, "since": None, "quiet_seconds": 0.0,
                "needed_seconds": needed, "db": str(paths[0]), "boards": boards}
    counts = totals
    busy = bool(counts["cards"]) or bool(counts["live_runs"]) or bool(counts["recent"])
    result = {"db": str(paths[0]), "dbs": [str(path) for path in paths],
              "port": int(port), "counts": counts, "boards": boards,
              "quiet_now": not busy, "needed_seconds": needed,
              "recent_seconds": int(recent_s), "at": int(now)}

    if state_path is None:
        state_path = quiet_state_path(data_dir, None)
    state_path = Path(state_path) if state_path else None
    previous = read_json(state_path, {}) if state_path else {}
    if not isinstance(previous, dict):
        previous = {}
    target_key = "|".join(sorted(str(path) for path in paths))
    try:
        previous_port = int(previous.get("port") or 0)
    except (TypeError, ValueError):
        previous_port = 0
    same_target = (str(previous.get("db") or "") == target_key
                   and previous_port == int(port))
    try:
        since = float(previous.get("since") or 0) if same_target else 0.0
    except (TypeError, ValueError):
        since = 0.0
    if busy:
        since = 0.0
        result.update({"state": QUIET_BUSY, "ok": False, "since": None, "quiet_seconds": 0.0,
                       "reason": ("идёт работа: running %d, ready %d, triage %d, "
                                  "todo-готовых %d, живых воркеров %d, свежих карточек %d"
                                  % (counts["running"], counts["ready"], counts["triage"],
                                     counts["todo_ready"], counts["live_runs"],
                                     counts["recent"]))})
    else:
        if since <= 0 or since > now + 10:
            since = now
        elapsed = max(0.0, now - since)
        result.update({"since": int(since), "quiet_seconds": int(elapsed)})
        if elapsed + 0.001 >= needed:
            result.update({"state": QUIET_CONFIRMED, "ok": True,
                           "reason": "тихо %d мин подряд" % int(elapsed // 60)})
        else:
            result.update({"state": QUIET_STARTED, "ok": False,
                           "reason": "тихо %d с из %d мин — ждём"
                                     % (int(elapsed), int(minutes))})
    if not state_path:
        result["state_note"] = ("каталог данных не указан — состояние «тихо» не сохраняется; "
                                "укажите --data-dir или --state-file")
    elif write:
        payload = {"db": target_key, "port": int(port), "since": result.get("since") or 0,
                   "last_check": int(now), "quiet_now": not busy,
                   "quiet_seconds": result.get("quiet_seconds") or 0,
                   "quiet_minutes": float(minutes), "recent_minutes": float(recent_minutes),
                   "counts": counts,
                   "boards": [{"db": item["db"], "counts": item["counts"]} for item in boards],
                   "waiting": bool(waiting),
                   "state": result["state"]}
        try:
            write_json(state_path, payload)
        except OSError as exc:
            result["state_note"] = "не записал состояние: %s" % exc
    return result


# ─────────────────────────────────────────────────────────── 2. эталон
def baseline_from_db(db: Path) -> dict:
    """Запасной эталон, когда сервер не отвечает: только счётчики доски."""
    out = {"source": "db", "board": {}, "rooms": {}, "decisions": None}
    try:
        conn = sqlite_ro(db)
        try:
            rows = conn.execute("SELECT lower(status), COUNT(*) FROM tasks GROUP BY 1").fetchall()
            out["board"] = {str(row[0]): int(row[1]) for row in rows}
            out["board"]["total"] = sum(int(row[1]) for row in rows)
        finally:
            conn.close()
    except (sqlite3.Error, OSError) as exc:
        out["error"] = str(exc)[:200]
    return out


def capture_baseline(port: int, db: Path | None) -> dict:
    """Эталон ДО остановки: статусы решений, needs_you, backlog, счётчики доски."""
    data = health(port)
    if not data:
        base = baseline_from_db(db) if db and db.is_file() else {"source": "none"}
        base["at"] = now_iso()
        return base
    app = data.get("app") if isinstance(data.get("app"), dict) else {}
    engine = data.get("engine") if isinstance(data.get("engine"), dict) else {}
    tasks = engine.get("tasks") if isinstance(engine.get("tasks"), dict) else {}
    base = {"source": "http", "at": now_iso(), "version": str(app.get("version") or ""),
            "board": {"total": int(tasks.get("total") or 0), "done": int(tasks.get("done") or 0),
                      "blocked": int(tasks.get("blocked") or 0),
                      "active": int(tasks.get("active") or 0)},
            "rooms": {}, "decisions": {}}
    status, rooms = http_get(port, "/api/rooms?include_archived=1")
    if status != 200 or not isinstance(rooms, dict):
        base["rooms_error"] = "список комнат не получен (код %s)" % status
        return base
    for room in rooms.get("rooms") or []:
        if not isinstance(room, dict) or not room.get("id"):
            continue
        room_id = str(room["id"])
        entry = {"status": {}, "needs_you": 0, "requests": 0, "backlog": 0,
                 "counters": room.get("counters") if isinstance(room.get("counters"), dict) else {}}
        st, payload = http_get(port, "/api/rooms/%s/requests?limit=100" % room_id)
        items = (payload or {}).get("items") if isinstance(payload, dict) else None
        if st == 200 and isinstance(items, list):
            for item in items:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                rid = str(item["id"])
                entry["requests"] += 1
                entry["status"][str(item.get("status") or "")] = (
                    entry["status"].get(str(item.get("status") or ""), 0) + 1)
                if item.get("needs_you"):
                    entry["needs_you"] += 1
                dst, detail = http_get(port, "/api/requests/%s" % rid, timeout=8.0)
                decisions = (detail or {}).get("decisions") if isinstance(detail, dict) else None
                if dst == 200 and isinstance(decisions, list):
                    row = {}
                    for decision in decisions:
                        if isinstance(decision, dict) and decision.get("id"):
                            row[str(decision["id"])] = str(decision.get("status") or "proposed")
                    base["decisions"][rid] = row
        st, payload = http_get(port, "/api/rooms/%s/backlog" % room_id)
        items = (payload or {}).get("items") if isinstance(payload, dict) else None
        if st == 200 and isinstance(items, list):
            entry["backlog"] = len(items)
        base["rooms"][room_id] = entry
    return base


def compare_baseline(before: dict, after: dict) -> dict:
    """Сверка: что ухудшилось. Возвращает `{ok, degraded, details[], notes[]}`."""
    details, notes, degraded = [], [], []
    if not before or before.get("source") == "none":
        return {"ok": True, "degraded": [], "details": [],
                "notes": ["эталон не снят — сверять не с чем"]}
    if not after or after.get("source") == "none":
        return {"ok": True, "degraded": [], "details": [],
                "notes": ["после переноса сервер не ответил — сверка не выполнялась "
                          "(поломка уже видна по /api/health)"]}
    b_board = before.get("board") or {}
    a_board = after.get("board") or {}
    for key in ("total", "done"):
        if int(a_board.get(key) or 0) < int(b_board.get(key) or 0):
            degraded.append("карточек «%s» стало меньше: %s → %s"
                            % (key, b_board.get(key), a_board.get(key)))
    b_dec = before.get("decisions") or {}
    a_dec = after.get("decisions") or {}
    if b_dec and not a_dec:
        degraded.append("решения задач не прочитались после переноса")
    for rid, b_row in b_dec.items():
        a_row = a_dec.get(rid) or {}
        for did, b_status in b_row.items():
            a_status = a_row.get(did)
            if a_status is None:
                notes.append("решение %s/%s (%s) не найдено после переноса"
                             % (rid, did, b_status))
                continue
            if DECISION_RANK.get(a_status, 0) < DECISION_RANK.get(b_status, 0):
                degraded.append("решение %s/%s: %s → %s" % (rid, did, b_status, a_status))
            elif a_status != b_status:
                notes.append("решение %s/%s: %s → %s" % (rid, did, b_status, a_status))
    for room_id, b_room in (before.get("rooms") or {}).items():
        a_room = (after.get("rooms") or {}).get(room_id) or {}
        if int(a_room.get("backlog") or 0) < int(b_room.get("backlog") or 0):
            notes.append("комната %s: backlog %s → %s"
                         % (room_id, b_room.get("backlog"), a_room.get("backlog")))
        details.append("%s: задач %s→%s, ждут вас %s→%s, backlog %s→%s"
                       % (room_id, b_room.get("requests"), a_room.get("requests"),
                          b_room.get("needs_you"), a_room.get("needs_you"),
                          b_room.get("backlog"), a_room.get("backlog")))
    return {"ok": not degraded, "degraded": degraded, "details": details, "notes": notes}


# ─────────────────────────────────────────────────────────── 3. бэкап и файлы
def backup(live: Path, version: str, backup_root: Path, stamp_text: str,
           data_dir: Path | None = None) -> dict:
    """Копия кода и данных боевого дерева. Ничего не удаляет и не перезаписывает.

    Данные копируются РОВНО ОДИН РАЗ: из копии кода каталог данных исключён,
    иначе в бэкапе лежали бы две копии (и он был бы вдвое больше).
    """
    target = Path(backup_root) / ("team-room-live-pre-%s-%s" % (version, stamp_text))
    if target.exists():
        raise SystemExit("ОТКАЗ: папка бэкапа уже есть: %s" % target)
    code = target / "code"
    data = Path(data_dir).expanduser() if data_dir else live / "data"
    ignore_parts = {"__pycache__", ".git", "node_modules", ".pytest_cache", ".mypy_cache"}

    def _ignore_code(dir_path, names):
        ignored = {name for name in names if name in ignore_parts}
        try:
            at_root = Path(dir_path).resolve() == live.resolve()
        except OSError:
            at_root = False
        if at_root:
            for name in names:
                try:
                    if (Path(dir_path) / name).resolve() == data.resolve():
                        ignored.add(name)
                except OSError:
                    pass
        return ignored

    started = time.time()
    target.mkdir(parents=True, exist_ok=False)
    shutil.copytree(live, code, ignore=_ignore_code, symlinks=False, dirs_exist_ok=True)
    if data.is_dir():
        shutil.copytree(data, target / "data",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.tmp-*",
                                                      LOCK_NAME),
                        symlinks=False, dirs_exist_ok=True)
    size = dir_size(target)
    meta = {"live_root": str(live), "version": version, "at": now_iso(),
            "seconds": round(time.time() - started, 1), "bytes": size,
            "data_dir": str(data), "has_data": (target / "data").is_dir(),
            "files": sum(1 for _b, _d, files in os.walk(target) for _f in files)}
    write_json(target / "backup.json", meta)
    return {"path": str(target), "code": str(code), "meta": meta}


def build_version(build: Path) -> str:
    try:
        return (build / "VERSION").read_text(encoding="utf-8").strip().splitlines()[0].strip()
    except (OSError, IndexError, ValueError):
        return ""


def release_manifest(build: Path) -> list[str]:
    """Манифест сборки: ровно файлы релизной папки без данных и служебного мусора.

    Если рядом лежит список `RELEASE-MANIFEST.json` (его пишет сборка), берём его —
    тогда копируется именно то, что собрано, а не «всё, что нашли».
    """
    explicit = read_json(build / "RELEASE-MANIFEST.json", None)
    if isinstance(explicit, list):
        return [str(item).replace("\\", "/") for item in explicit if str(item).strip()]
    out = []
    for base, dirs, files in os.walk(build):
        dirs[:] = sorted(d for d in dirs if d not in IGNORE_PARTS)
        for name in sorted(files):
            rel = Path(base, name).relative_to(build).as_posix()
            if any(part in IGNORE_PARTS for part in rel.split("/")):
                continue
            if name.endswith((".pyc", ".pyo")):
                continue
            out.append(rel)
    return sorted(out)


def copy_manifest(build: Path, live: Path, manifest: list[str]) -> dict:
    """Копирование ровно перечисленных файлов. Ничего не удаляет."""
    copied, skipped, errors, total = [], [], [], 0
    for rel in manifest:
        src = build / rel
        dst = live / rel
        if not src.is_file():
            errors.append("нет в сборке: %s" % rel)
            continue
        if dst.is_dir():
            errors.append("на боевом это папка: %s" % rel)
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        except OSError as exc:
            errors.append("%s: %s" % (rel, exc))
            continue
        copied.append(rel)
        try:
            total += src.stat().st_size
        except OSError:
            pass
    expected = {rel for rel in manifest}
    for folder in ("server", "tools", "web", "desktop-plugin"):
        base = live / folder
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if path.is_file() and path.suffix in (".py", ".js", ".css", ".html"):
                rel = path.relative_to(live).as_posix()
                if rel not in expected and "__pycache__" not in rel:
                    skipped.append(rel)
    return {"copied": copied, "errors": errors, "extra_in_live": sorted(skipped),
            "bytes": total}


def restore_code(code_backup: Path, live: Path) -> dict:
    """Откат: файлы кода из бэкапа поверх боевого дерева. Данные не трогаем."""
    count, errors = 0, []
    if not code_backup.is_dir():
        return {"files": 0, "errors": ["нет папки кода в бэкапе: %s" % code_backup]}
    for base, dirs, files in os.walk(code_backup):
        dirs[:] = [d for d in dirs if d not in IGNORE_PARTS]
        for name in files:
            src = Path(base, name)
            rel = src.relative_to(code_backup)
            dst = live / rel
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                count += 1
            except OSError as exc:
                errors.append("%s: %s" % (rel.as_posix(), exc))
    return {"files": count, "errors": errors}


def install_plugin(build: Path, hermes_home: Path | None) -> dict:
    """Плагин Hermes: положить свежий рядом с Hermes и сверить отпечаток."""
    source = build / "desktop-plugin" / "plugin.js"
    if not source.is_file():
        return {"ok": False, "detail": "в сборке нет desktop-plugin/plugin.js"}
    if not hermes_home:
        return {"ok": False, "detail": "папка Hermes не указана — плагин не проверен"}
    target = Path(hermes_home) / "desktop-plugins" / "team-room" / "plugin.js"
    try:
        if target.is_file() and sha256_file(target) == sha256_file(source):
            return {"ok": True, "detail": "плагин уже совпадает", "path": str(target)}
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        return {"ok": sha256_file(target) == sha256_file(source),
                "detail": "плагин обновлён", "path": str(target)}
    except OSError as exc:
        return {"ok": False, "detail": "плагин не установлен: %s" % exc}


# ─────────────────────────────────────────────────────────── 4. остановка/запуск
def run_tool(live: Path, name: str, args: list[str], timeout: int = 120) -> dict:
    path = live / "tools" / name
    if not path.is_file():
        return {"ok": False, "code": -1, "out": "нет %s в боевом дереве" % name}
    try:
        result = subprocess.run([sys.executable, str(path)] + list(args),
                                cwd=str(live), capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "code": -1, "out": str(exc)}
    out = ((result.stdout or "") + (result.stderr or "")).strip()
    return {"ok": result.returncode == 0, "code": result.returncode, "out": out[-4000:]}


def stop_server(live: Path, port: int) -> dict:
    """Только штатный стоп по pid-файлу — без taskkill и без чужих процессов."""
    result = run_tool(live, "stop_team_room.py", ["--port", str(port)], timeout=60)
    deadline = time.time() + 15
    while time.time() < deadline and port_open(port):
        time.sleep(0.3)
    result["port_free"] = not port_open(port)
    return result


def start_server(live: Path, port: int, hermes_home: Path | None, wait_s: int = GUARD_WAIT_S) -> dict:
    args = ["--project-root", str(live), "--port", str(port)]
    if hermes_home:
        args += ["--hermes-home", str(hermes_home)]
    limit = reset_guard_rate_limit(live, port)
    result = run_tool(live, "team_room_guard.py", args, timeout=int(wait_s) + 60)
    result["rate_limit"] = limit
    deadline = time.time() + wait_s
    last = ""
    while time.time() < deadline:
        version = health_version(port)
        if version:
            result.update({"up": True, "version": version})
            return result
        last = "сервер не отвечает" if not port_open(port) else "порт занят, health молчит"
        time.sleep(1.0)
    result.update({"up": False, "version": "", "wait_note": last})
    return result


def reset_guard_rate_limit(live: Path, port: int, window_s: int = 600, limit: int = 3) -> dict:
    """Снять ограничение частоты запуска сторожа перед штатным перезапуском.

    Сторож не поднимает сервер чаще `limit` раз за `window_s` (защита от циклов).
    Перенос — это остановка и запуск по команде человека: без сброса счётчика
    откат после неудачного переноса не смог бы поднять старую версию. Правится
    только служебный `data/state/guard.json` (не доска и не данные комнат).
    """
    path = live / "data" / "state" / "guard.json"
    state = read_json(path, {}) or {}
    if not isinstance(state, dict):
        return {"reset": False, "reason": "guard.json не читается"}
    now = time.time()
    starts = [float(value) for value in (state.get("starts") or [])
              if isinstance(value, (int, float))]
    fresh = [value for value in starts if now - value < window_s and value <= now + 10]
    if len(fresh) < limit:
        return {"reset": False, "starts": len(fresh)}
    state["starts"] = [value for value in starts if value not in fresh]
    try:
        write_json(path, state)
    except OSError as exc:
        return {"reset": False, "reason": "не записал guard.json: %s" % exc}
    return {"reset": True, "removed": len(fresh)}


def wait_health_version(port: int, version: str, wait_s: int = 90) -> dict:
    deadline = time.time() + wait_s
    got = ""
    while time.time() < deadline:
        got = health_version(port)
        if got:
            return {"ok": got == version, "version": got}
        time.sleep(1.0)
    return {"ok": False, "version": got}


# ─────────────────────────────────────────────────────────── 5. проверки после
def probe_routes(port: int) -> dict:
    """19 маршрутов: любой 5xx — провал. 4xx допустим (нет объекта — не поломка)."""
    status, rooms = http_get(port, "/api/rooms?include_archived=1")
    room_ids, rids = [], []
    if status == 200 and isinstance(rooms, dict):
        for room in rooms.get("rooms") or []:
            if isinstance(room, dict) and room.get("id"):
                room_ids.append(str(room["id"]))
    room = room_ids[0] if room_ids else ""
    if room:
        st, payload = http_get(port, "/api/rooms/%s/requests?limit=5" % room)
        items = (payload or {}).get("items") if isinstance(payload, dict) else None
        if st == 200 and isinstance(items, list):
            rids = [str(item["id"]) for item in items if isinstance(item, dict) and item.get("id")]
    paths = list(FIXED_ROUTES)
    if room:
        paths += [item.format(room=room) for item in ROOM_ROUTES]
    else:
        paths += [item.format(room="__none__") for item in ROOM_ROUTES]
    if rids:
        paths += [item.format(rid=rids[0]) for item in REQUEST_ROUTES]
    else:
        paths += [item.format(rid="__none__") for item in REQUEST_ROUTES]
    paths = paths[:19]
    results, bad = [], []
    for path in paths:
        code, _data = http_get(port, path, timeout=15.0)
        results.append({"path": path, "code": code})
        if code == 0 or code >= 500:
            bad.append({"path": path, "code": code})
    return {"paths": len(results), "bad": bad, "results": results, "ok": not bad}


def probe_today_speed(port: int, limit_s: float | None = None,
                      timeout_s: float | None = None, get=None, sleep=None) -> dict:
    """Скорость ``/api/today``: прогрев до 3 GET, два замера, лучший из последних двух.

    После перезапуска сервер собирает ответ с нуля, поэтому первые запросы —
    прогрев (до ``TODAY_WARMUP_MAX`` подряд; если ответ уже в пороге, прогрев
    прекращается). Затем ``TODAY_MEASURE_COUNT`` замера тёплого ответа с
    тайм-аутом ``TODAY_PROBE_TIMEOUT_S``; порог ``TODAY_WARM_LIMIT_S``
    проверяется по ЛУЧШЕМУ из последних двух. Одиночный шумный замер не повод
    откатывать перенос, но реальные 3 с не проходят: оба замера медленные —
    провал с перечнем времён (прогрев + измерения).

    Возвращает ``{ok, seconds, attempts, warmup, limit, timeout, error}``.
    """
    limit = float(TODAY_WARM_LIMIT_S if limit_s is None else limit_s)
    timeout = float(TODAY_PROBE_TIMEOUT_S if timeout_s is None else timeout_s)
    fetch = get or (lambda path, t: http_get(port, path, timeout=t))
    wait = sleep or time.sleep

    def timed(path: str) -> tuple:
        t0 = time.monotonic()
        code, _data = fetch(path, timeout)
        return int(code or 0), time.monotonic() - t0

    warmup: list = []
    for index in range(TODAY_WARMUP_MAX):
        code, spent = timed("/api/today")
        warmup.append(round(spent, 3))
        if code != 200:
            return {"ok": False, "seconds": round(spent, 3), "attempts": [],
                    "warmup": warmup, "limit": limit, "timeout": timeout,
                    "error": "прогрев /api/today: код %s (попытка %d)" % (code, index + 1)}
        if spent <= limit:
            break
    attempts: list = []
    codes: list = []
    for index in range(TODAY_MEASURE_COUNT):
        code, spent = timed("/api/today")
        codes.append(code)
        attempts.append(round(spent, 3))
        if index == 0 and (code != 200 or spent > limit):
            wait(TODAY_RETRY_PAUSE_S)
    good = [sec for sec, code in zip(attempts, codes) if code == 200]
    if not good:
        error = "тёплый /api/today: код %s" % (codes[-1] if codes else 0)
        return {"ok": False, "seconds": attempts[-1] if attempts else None,
                "attempts": attempts, "warmup": warmup, "limit": limit,
                "timeout": timeout, "error": error}
    best = min(good)
    if best <= limit:
        return {"ok": True, "seconds": round(best, 3), "attempts": attempts,
                "warmup": warmup, "limit": limit, "timeout": timeout, "error": ""}
    error = ("тёплый /api/today: лучший из %d = %.2f с > %.1f с "
             "(измерения: %s; прогрев: %s)" % (
                 len(attempts), best, limit,
                 ", ".join("%.2f" % a for a in attempts),
                 ", ".join("%.2f" % a for a in warmup)))
    return {"ok": False, "seconds": round(best, 3), "attempts": attempts,
            "warmup": warmup, "limit": limit, "timeout": timeout, "error": error}


def check_dead_ends(live: Path, port: int, report_path: Path) -> dict:
    script = live / "tools" / "check_dead_ends.py"
    if not script.is_file():
        return {"ok": None, "detail": "проверка «без тупиков» недоступна: нет tools/check_dead_ends.py"}
    try:
        result = subprocess.run([sys.executable, str(script),
                                 "--base", "http://127.0.0.1:%d" % port,
                                 "--json", str(report_path), "--quiet"],
                                cwd=str(live), capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=240)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": None, "detail": "проверка «без тупиков» не запустилась: %s" % exc}
    report = read_json(report_path, {}) or {}
    dead = report.get("dead_ends") if isinstance(report, dict) else None
    count = len(dead) if isinstance(dead, list) else None
    if count is None:
        count = report.get("dead") if isinstance(report.get("dead"), int) else None
    ok = (count == 0) if count is not None else (result.returncode == 0)
    return {"ok": ok, "count": count,
            "detail": (result.stdout or result.stderr or "").strip()[-1500:]}


# ─────────────────────────────────────────────────────────── 6. журнал
def journal_text(payload: dict) -> str:
    version = payload.get("version") or "?"
    lines = ["# Перенос Team Room %s на боевой — %s" % (version, payload.get("at") or now_iso()), ""]
    lines.append("- Итог: **%s**" % payload.get("result"))
    lines.append("- Режим: %s" % payload.get("mode"))
    lines.append("- Боевое дерево: `%s`" % payload.get("live_root"))
    lines.append("- Дерево сборки: `%s`" % payload.get("build_root"))
    lines.append("- Порт: %s" % payload.get("port"))
    lines.append("- Бэкап: `%s`" % payload.get("backup"))
    lines.append("- Эталон: `%s` (источник: %s)" % (payload.get("baseline_path"),
                                                    payload.get("baseline_source")))
    lines.append("")
    lines.append("## Шаги")
    lines.append("")
    lines.append("| Шаг | Итог | Подробности |")
    lines.append("|---|---|---|")
    for step in payload.get("steps") or []:
        lines.append("| %s | %s | %s |" % (step.get("name"), step.get("status"),
                                           str(step.get("detail") or "").replace("|", "/")))
    checks = payload.get("checks") or {}
    lines += ["", "## Проверки после запуска", ""]
    for key, value in checks.items():
        lines.append("- %s: %s" % (key, value))
    compare = payload.get("compare") or {}
    lines += ["", "## Сверка с эталоном", ""]
    if compare.get("details"):
        for row in compare["details"]:
            lines.append("- %s" % row)
    else:
        lines.append("- сравнение не выполнялось")
    if compare.get("degraded"):
        lines += ["", "**Ухудшения:**", ""] + ["- %s" % item for item in compare["degraded"]]
    if compare.get("notes"):
        lines += ["", "Замечено (не откат):", ""] + ["- %s" % item for item in compare["notes"]]
    if payload.get("rollback"):
        lines += ["", "## Откат", "", payload["rollback"]]
    if payload.get("not_checked"):
        lines += ["", "## Не проверено", ""] + ["- %s" % item for item in payload["not_checked"]]
    return "\n".join(lines).rstrip() + "\n"


def write_journal(vault: Path | None, version: str, text: str, fallback: Path | None) -> str:
    name = "Перенос-%s.md" % version
    if vault:
        path = Path(vault) / JOURNAL_SUBDIR / name
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            return str(path)
        except OSError:
            pass
    if fallback:
        try:
            fallback.parent.mkdir(parents=True, exist_ok=True)
            path = Path(fallback) / name
            path.write_text(text, encoding="utf-8")
            return str(path)
        except OSError:
            pass
    return ""


# ─────────────────────────────────────────────────────────── 7. главный ход
class Report:
    def __init__(self, mode: str):
        self.mode = mode
        self.steps: list[dict] = []
        self.payload: dict = {}

    def step(self, name: str, ok, detail: str = "") -> None:
        status = "—" if ok is None else ("ок" if ok else "нет")
        self.steps.append({"name": name, "status": status, "detail": detail})
        print("%-28s %s %s" % (name, status, detail))


def preflight(live: Path, build: Path, port: int) -> list[str]:
    problems = []
    if not (live / "server" / "app.py").is_file():
        problems.append("в боевом дереве нет server/app.py: %s" % live)
    if not (build / "server" / "app.py").is_file():
        problems.append("в дереве сборки нет server/app.py: %s" % build)
    if not build_version(build):
        problems.append("в дереве сборки нет VERSION")
    if under(live, build) or under(build, live):
        problems.append("дерево сборки и боевое дерево не должны вкладываться друг в друга")
    if live.resolve() == ROOT.resolve():
        problems.append("это рабочая копия разработки, а не боевое дерево: %s" % live)
    if build.resolve() == ROOT.resolve():
        problems.append("дерево сборки — рабочая копия разработки; укажите собранный релиз "
                        "(dist/team-room-<версия>)")
    if under(ROOT, live):
        problems.append("рабочая копия разработки лежит внутри боевого дерева — отказ")
    if not 1 <= int(port) <= 65535:
        problems.append("некорректный порт: %s" % port)
    return problems


def deploy(args, live: Path, build: Path, version: str, report: Report) -> int:
    port = int(args.port)
    data_dir = Path(args.data_dir) if args.data_dir else live / "data"
    vault = Path(args.vault_dir) if args.vault_dir else default_vault_dir(live)
    backup_root = Path(args.backup_root) if args.backup_root else default_backup_root(live)
    db_hint = Path(args.db) if args.db else guess_db(data_dir)
    hermes_home = Path(args.hermes_home) if args.hermes_home else None
    baseline_path = None
    result_code = 0
    rollback_text = ""

    # 1. тишина
    quiet = check_quiet(port, minutes=args.quiet_minutes,
                        stale_after_s=args.stale_run_hours * 3600.0,
                        dbs=all_board_dbs(port, db_hint), data_dir=data_dir,
                        recent_minutes=args.recent_minutes,
                        state_path=Path(args.state_file) if args.state_file else None)
    quiet_now_counts = quiet.get("counts") or {}
    quiet_detail = quiet.get("reason", "")
    if quiet_now_counts:
        quiet_detail += (" (running %d, ready %d, triage %d, todo-готовых %d, "
                         "воркеров %d, свежих %d)"
                         % (quiet_now_counts.get("running", 0), quiet_now_counts.get("ready", 0),
                            quiet_now_counts.get("triage", 0), quiet_now_counts.get("todo_ready", 0),
                            quiet_now_counts.get("live_runs", 0), quiet_now_counts.get("recent", 0)))
    report.step("Тишина", quiet["state"] == QUIET_CONFIRMED, quiet_detail)
    if quiet["state"] != QUIET_CONFIRMED:
        report.payload.update({"result": "отказ: не тихо", "compare": {},
                               "not_checked": ["перенос не начинался"]})
        finish(args, live, build, version, report, baseline_path, vault, None)
        return 3

    # 2. эталон
    baseline = capture_baseline(port, db_hint)
    stamp_text = stamp()
    target = backup_root / ("team-room-live-pre-%s-%s" % (version, stamp_text))
    baseline_path = target / ("baseline-pre-%s.json" % version)
    report.step("Эталон", bool(baseline.get("board") or baseline.get("rooms")),
                "источник %s, комнат %d" % (baseline.get("source"), len(baseline.get("rooms") or {})))

    # 3. бэкап
    try:
        saved = backup(live, version, backup_root, stamp_text, data_dir=data_dir)
    except (OSError, SystemExit) as exc:
        report.step("Бэкап", False, str(exc))
        report.payload.update({"result": "отказ: бэкап не сделан", "compare": {}})
        finish(args, live, build, version, report, baseline_path, vault, None)
        return 3
    report.step("Бэкап", True, "%s (%s)" % (saved["path"], human_mb(saved["meta"]["bytes"])))
    try:
        target.mkdir(parents=True, exist_ok=True)
        write_json(baseline_path, baseline)
    except OSError as exc:
        report.step("Эталон на диск", False, str(exc))

    # 4. манифест сборки
    manifest = release_manifest(build)
    report.step("Манифест сборки", bool(manifest), "%d файлов" % len(manifest))

    # 5. остановка
    stopped = stop_server(live, port)
    report.step("Остановка", stopped.get("ok") and stopped.get("port_free"),
                (stopped.get("out") or "")[:300])
    if not stopped.get("port_free"):
        report.step("Перенос", False, "порт занят — останавливаюсь, ничего не менял")
        report.payload.update({"result": "отказ: порт не освободился", "compare": {}})
        finish(args, live, build, version, report, baseline_path, vault, None)
        return 3

    # 6. копирование
    copied = copy_manifest(build, live, manifest)
    ok_copy = bool(copied["copied"]) and not copied["errors"]
    report.step("Файлы сборки", ok_copy, "%d скопировано, %d ошибок"
                % (len(copied["copied"]), len(copied["errors"])))
    if copied["errors"]:
        rollback_text = "копирование не удалось: " + "; ".join(copied["errors"][:5])

    # 7. плагин
    plugin = install_plugin(build, hermes_home) if hermes_home else {
        "ok": None, "detail": "папка Hermes не указана — плагин не проверен"}
    report.step("Плагин", plugin.get("ok"), plugin.get("detail", ""))

    # 8. запуск
    started = start_server(live, port, hermes_home, wait_s=args.wait)
    if (started.get("rate_limit") or {}).get("reset"):
        report.step("Ограничение сторожа", True,
                    "снят счётчик частоты запуска (%s) — иначе перезапуск не состоялся бы"
                    % (started["rate_limit"].get("removed") or ""))
    health_data = health(port)
    app = health_data.get("app") if isinstance(health_data.get("app"), dict) else {}
    got_version = str(app.get("version") or "")
    version_ok = got_version == version
    report.step("Запуск", bool(started.get("up")) and version_ok,
                "%s, версия %s" % ("поднялся" if started.get("up") else "не отвечает",
                                   got_version or "—"))

    # 9. проверки
    probes = probe_routes(port) if started.get("up") else {"ok": False, "bad": [], "paths": 0}
    report.step("19 маршрутов", probes.get("ok"),
                "проверено %d, сбоев %d" % (probes.get("paths"), len(probes.get("bad") or [])))
    today_speed = (probe_today_speed(port) if started.get("up")
                   else {"ok": False, "seconds": None, "attempts": [], "error": "сервер не поднялся"})
    report.step("Скорость /api/today", today_speed.get("ok"),
                ("тёплый ответ %.2f с (порог %.1f с, попытки: %s)" % (
                    float(today_speed.get("seconds") or 0.0), today_speed.get("limit") or 0.0,
                    ", ".join("%.2f" % a for a in today_speed.get("attempts") or [])))
                if today_speed.get("ok") else str(today_speed.get("error") or "медленно")[:200])
    dead_path = Path(args.dead_ends_json) if args.dead_ends_json else (
        Path(target) / "dead-ends.json" if target.exists() else Path(os.environ.get("TEMP", ".")) / "dead-ends.json")
    dead = check_dead_ends(live, port, dead_path) if started.get("up") else {"ok": None, "count": None}
    dead_detail = (dead.get("detail") or "").strip().splitlines()
    report.step("Без тупиков", dead.get("ok"),
                str(dead.get("count") if dead.get("count") is not None
                    else (dead_detail[0] if dead_detail else ""))[:200])

    # 10. сверка
    after = capture_baseline(port, db_hint) if started.get("up") else {"source": "none"}
    compare = compare_baseline(baseline, after)
    report.step("Сверка с эталоном", compare["ok"],
                "ухудшений %d" % len(compare["degraded"]))

    checks = {
        "/api/health": ("сервер не ответил" if not got_version else
                        "версия %s — %s" % (got_version, "совпадает" if version_ok else "НЕ совпадает")),
        "маршруты без 5xx": "%d проверено, сбоев %d" % (probes.get("paths"), len(probes.get("bad") or [])),
        "скорость /api/today": ("тёплый ответ %.2f с (порог %.1f с)" % (
            float(today_speed.get("seconds") or 0.0), today_speed.get("limit") or 0.0)
            if today_speed.get("ok") else str(today_speed.get("error") or "медленно")),
        "без тупиков": (str(dead.get("count")) if dead.get("count") is not None else "не проверено"),
        "плагин": plugin.get("detail", ""),
        "потеряно файлов": "ошибок копирования %d" % len(copied["errors"]),
    }

    failed = (not ok_copy or not version_ok or not started.get("up") or not probes.get("ok")
              or not today_speed.get("ok")
              or dead.get("ok") is False or not compare["ok"])
    if not failed:
        report.step("Итог", True, "перенос выполнен")
        report.payload.update({"result": "перенос выполнен", "checks": checks, "compare": compare,
                               "rollback": ""})
        finish(args, live, build, version, report, baseline_path, vault, saved)
        return 0

    # 11. откат
    reasons = []
    if not ok_copy:
        reasons.append("ошибки копирования")
    if not version_ok:
        reasons.append("версия после запуска %r вместо %r" % (got_version, version))
    if not started.get("up"):
        reasons.append("сервер не поднялся")
    if probes.get("bad"):
        reasons.append("5xx/нет ответа: %s" % ", ".join(
            "%s=%s" % (item["path"], item["code"]) for item in probes["bad"][:5]))
    if not today_speed.get("ok"):
        reasons.append("медленный /api/today: %s" % str(today_speed.get("error") or "порог"))
    if dead.get("ok") is False:
        reasons.append("тупики: %s" % dead.get("count"))
    reasons += compare["degraded"]
    if rollback_text:
        reasons.insert(0, rollback_text)
    report.payload.update({"checks": checks, "compare": compare})

    stop_server(live, port)
    restored = restore_code(Path(saved["code"]), live)
    started_back = start_server(live, port, hermes_home, wait_s=args.wait)
    back_version = health_version(port)
    ok_back = bool(started_back.get("up"))
    rollback_text = ("Откат %s: файлов вернул %d, сервер %s, версия %s. Причина: %s"
                     % ("выполнен" if ok_back else "НЕ УДАЛСЯ", restored["files"],
                        "поднялся" if ok_back else "не отвечает", back_version or "—",
                        "; ".join(reasons)))
    if (started_back.get("rate_limit") or {}).get("reset"):
        rollback_text += " (перед откатом снят счётчик частоты запуска сторожа)"
    report.step("Откат", ok_back, rollback_text)
    report.payload.update({"result": "откат: " + "; ".join(reasons), "rollback": rollback_text})
    finish(args, live, build, version, report, baseline_path, vault, saved)
    return 4 if ok_back else 5


def finish(args, live: Path, build: Path, version: str, report: Report,
           baseline_path: Path | None, vault: Path | None, saved: dict | None) -> None:
    payload = dict(report.payload)
    payload.setdefault("checks", {})
    payload.setdefault("compare", {})
    payload.update({
        "at": now_iso(), "mode": report.mode, "version": version,
        "live_root": str(live), "build_root": str(build), "port": int(args.port),
        "backup": (saved or {}).get("path", "") or str(getattr(args, "backup_root", "")),
        "baseline_path": str(baseline_path or ""),
        "baseline_source": (read_json(baseline_path, {}) or {}).get("source", "") if baseline_path else "",
        "steps": report.steps,
    })
    text = journal_text(payload)
    path = write_journal(vault, version, text, baseline_path.parent if baseline_path else None)
    print("Журнал: %s" % (path or "не записан"))


def _live_http(port: int, path: str, *, method: str = "GET", body: dict | None = None,
               timeout: float = 5.0) -> dict:
    """Локальный HTTP-вызов боевого сервера (только 127.0.0.1) для паузы/пуска корней."""
    import urllib.request
    url = "http://127.0.0.1:%d%s" % (int(port), path)
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - localhost
        raw = resp.read().decode("utf-8", "replace")
    try:
        return json.loads(raw or "{}")
    except ValueError:
        return {"raw": raw}


def pause_live_roots(port: int, report: Report | None = None) -> list:
    """1.18.0 (B): поставить все корни задач на паузу (по API приложения)."""
    paused = []
    try:
        rooms = _live_http(port, "/api/rooms")
        rows = rooms.get("rooms") if isinstance(rooms, dict) else rooms
        rows = rows if isinstance(rows, list) else []
    except Exception as exc:  # noqa: BLE001 - деплой не должен падать из-за паузы
        if report is not None:
            report.step("Пауза корней", False, str(exc)[:160])
        return []
    for room in rows:
        if not isinstance(room, dict) or not room.get("id") or room.get("archived"):
            continue
        try:
            res = _live_http(port, "/api/rooms/%s/requests?limit=100" % room["id"])
            items = res.get("items") if isinstance(res, dict) else []
            for item in items or []:
                rid = str((item or {}).get("root_id") or (item or {}).get("id") or "")
                if not rid:
                    continue
                out = _live_http(port, "/api/requests/%s/actions" % rid, method="POST",
                                 body={"action": "pause_root", "by": "deploy",
                                       "reason": "обновление сервера"})
                if out.get("paused"):
                    paused.append({"room": room["id"], "root_id": rid, "port": int(port)})
        except Exception:  # noqa: BLE001 - один корень не валит паузу
            continue
    if report is not None:
        report.step("Пауза корней", True, "корней на паузе: %d" % len(paused))
    return paused


def resume_live_roots(paused: list, report: Report | None = None) -> list:
    """1.18.0 (B): «Пуск» корням после обновления (та же механика, что у кнопки)."""
    resumed = []
    for row in paused or []:
        rid = str((row or {}).get("root_id") or "")
        if not rid:
            continue
        try:
            out = _live_http(int(row.get("port") or DEFAULT_PORT),
                             "/api/requests/%s/actions" % rid, method="POST",
                             body={"action": "start_root", "by": "deploy"})
            if out.get("ok"):
                resumed.append(rid)
        except Exception:  # noqa: BLE001
            continue
    if report is not None:
        report.step("Пуск корней", True, "возвращено в очередь: %d" % len(resumed))
    return resumed


def wait_quiet_deploy(args, live: Path, build: Path, version: str, report: Report) -> int:
    """Ждать «тихо» своим циклом и сразу перенести; не дождался — код 6 без действий."""
    port = int(args.port)
    data_dir = Path(args.data_dir) if args.data_dir else live / "data"
    db_hint = Path(args.db) if args.db else guess_db(data_dir)
    limit_min = max(0.0, float(args.max_wait_min))
    deadline = time.time() + limit_min * 60.0
    poll = max(0.2, float(args.poll_seconds))
    # 1.18.0 (B): --pause-roots — сначала пауза корней, окно «тихо» 2 мин, без воркеров.
    paused = pause_live_roots(port, report) if getattr(args, "pause_roots", False) else None
    if paused is not None:
        args.quiet_minutes = 2.0
        for row in paused:
            row["port"] = port
    report.step("Ожидание тишины", None,
                "до %g мин, проверка каждые %g с%s" % (
                    limit_min, poll,
                    ", окно 2 мин (корни на паузе)" if paused is not None else ""))
    last_reason = ""
    try:
        while True:
            quiet = check_quiet(port, minutes=args.quiet_minutes,
                                stale_after_s=args.stale_run_hours * 3600.0,
                                dbs=all_board_dbs(port, db_hint), data_dir=data_dir,
                                recent_minutes=args.recent_minutes,
                                state_path=Path(args.state_file) if args.state_file else None,
                                waiting=True)
            reason = str(quiet.get("reason") or "")
            if reason != last_reason:
                print("  %s: %s" % (quiet["state"], reason))
                last_reason = reason
            if quiet["state"] == QUIET_CONFIRMED:
                report.step("Дождались тишины", True, reason)
                return deploy(args, live, build, version, report)
            remaining = deadline - time.time()
            if remaining <= 0:
                detail = ("не дождался за %g мин (%s); ничего не менял" % (limit_min, reason))
                report.step("Ожидание тишины", False, detail)
                report.payload.update({"result": "не дождался тишины: " + reason,
                                       "compare": {}, "checks": {}})
                print("ИТОГ: %s" % detail)
                return RC_WAIT_TIMEOUT
            time.sleep(min(poll, remaining))
    finally:
        if paused is not None:
            resume_live_roots(paused, report)


def dry_run(args, live: Path, build: Path, version: str, report: Report) -> int:
    port = int(args.port)
    data_dir = Path(args.data_dir) if args.data_dir else live / "data"
    db_hint = Path(args.db) if args.db else guess_db(data_dir)
    quiet = check_quiet(port, minutes=args.quiet_minutes,
                        stale_after_s=args.stale_run_hours * 3600.0,
                        dbs=all_board_dbs(port, db_hint), data_dir=data_dir,
                        recent_minutes=args.recent_minutes,
                        state_path=Path(args.state_file) if args.state_file else None,
                        write=False)
    report.step("Тишина", quiet["state"] == QUIET_CONFIRMED, quiet.get("reason", ""))
    baseline = capture_baseline(port, db_hint)
    report.step("Эталон", bool(baseline.get("board") or baseline.get("rooms")),
                "источник %s, комнат %d" % (baseline.get("source"), len(baseline.get("rooms") or {})))
    manifest = release_manifest(build)
    report.step("Манифест сборки", bool(manifest), "%d файлов" % len(manifest))
    print("\nПлан: бэкап в %s, затем stop_team_room.py --port %d, копирование %d файлов, "
          "team_room_guard.py, проверки и сверка с эталоном."
          % ((Path(args.backup_root) if args.backup_root else default_backup_root(live))
             / ("team-room-live-pre-%s-%s" % (version, stamp())), port, len(manifest)))
    report.payload.update({"result": "пробный прогон (ничего не менялось)",
                           "compare": {}, "checks": {}})
    return 0 if quiet["state"] == QUIET_CONFIRMED else (2 if quiet["state"] == QUIET_BUSY else 1)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Безопасный перенос «Комнаты команды»: тишина, бэкап, эталон, сверка, откат")
    mode = ap.add_mutually_exclusive_group(required=False)
    mode.add_argument("--check-quiet", action="store_true", help="только проверка «тихо»")
    mode.add_argument("--dry-run", action="store_true", help="план без изменений (по умолчанию)")
    mode.add_argument("--wait-quiet", action="store_true",
                      help="ждать «тихо» до --max-wait-min, затем перенести")
    mode.add_argument("--deploy", action="store_true", help="перенос (нужны явные пути)")
    ap.add_argument("--live-root", default=None, help="боевое дерево (обязательно для --deploy)")
    ap.add_argument("--build-root", default=None, help="дерево сборки (обязательно для --deploy)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--data-dir", default=None, help="данные боевого (по умолчанию <live>/data)")
    ap.add_argument("--db", default=None, help="файл доски (по умолчанию из /api/health)")
    ap.add_argument("--backup-root", default=None,
                    help="куда класть бэкап (по умолчанию <корень Hermes>/Backups)")
    ap.add_argument("--vault-dir", default=None,
                    help="Vault для журнала переноса (по умолчанию <корень Hermes>/Vault)")
    ap.add_argument("--hermes-home", default=None, help="папка Hermes (плагин, сторож)")
    ap.add_argument("--state-file", default=None,
                    help="файл состояния «тихо» (по умолчанию <данные>/state/deploy-quiet.json)")
    ap.add_argument("--quiet-minutes", type=float, default=QUIET_MINUTES)
    ap.add_argument("--recent-minutes", type=float, default=RECENT_MINUTES,
                    help="карточка, которую трогали меньше N минут назад, считается работой")
    ap.add_argument("--stale-run-hours", type=float, default=12.0,
                    help="воркер без ended_at старше этого — считается зависшим, не живым")
    ap.add_argument("--max-wait-min", type=float, default=MAX_WAIT_MINUTES,
                    help="--wait-quiet: сколько ждать тишины, минут")
    ap.add_argument("--poll-seconds", type=float, default=POLL_SECONDS,
                    help="--wait-quiet: период проверки, секунд")
    ap.add_argument("--wait", type=int, default=GUARD_WAIT_S, help="сколько ждать сервер, с")
    ap.add_argument("--dead-ends-json", default=None)
    ap.add_argument("--json", default=None, help="куда записать итог (JSON)")
    ap.add_argument("--pause-roots", action="store_true",
                    help="1.18.0: перед обновлением поставить паузу на корни задач, "
                         "ждать без воркеров (окно «тихо» 2 мин), после — «Пуск»")
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    code = 1
    live = Path(args.live_root).expanduser() if args.live_root else None
    build = Path(args.build_root).expanduser() if args.build_root else None

    if args.check_quiet:
        data_dir = data_dir_for(live, args.data_dir)
        state = quiet_state_path(data_dir, args.state_file)
        if state is None:
            print("ОТКАЗ: не знаю каталог данных, чтобы запомнить «тихо» между вызовами. "
                  "Укажите --data-dir <данные> (обычно <боевое дерево>/data) "
                  "или --state-file <файл>.", file=sys.stderr)
            return 1
        db_hint = args.db or ""
        if not db_hint and data_dir:
            found = guess_db(data_dir)
            db_hint = str(found) if found else ""
        result = check_quiet(args.port, minutes=args.quiet_minutes,
                             stale_after_s=args.stale_run_hours * 3600.0,
                             dbs=all_board_dbs(args.port, db_hint or None),
                             data_dir=data_dir, recent_minutes=args.recent_minutes,
                             state_path=state)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.json:
            write_json(Path(args.json), result)
        return {QUIET_CONFIRMED: 0, QUIET_STARTED: 1, QUIET_BUSY: 2}.get(result["state"], 1)

    if not live or not build:
        print("ОТКАЗ: нужны явные --live-root и --build-root (боевой режим без них не работает).",
              file=sys.stderr)
        return 3
    problems = preflight(live, build, args.port)
    if problems:
        for item in problems:
            print("ОТКАЗ: %s" % item, file=sys.stderr)
        return 3
    version = build_version(build)
    if args.deploy:
        mode = "перенос"
    elif args.wait_quiet:
        mode = "ожидание и перенос"
    elif args.dry_run:
        mode = "пробный прогон"
    else:
        mode = "пробный прогон (по умолчанию, ничего не меняет)"
    report = Report(mode)
    print("Team Room %s: %s\n  боевое: %s\n  сборка: %s" % (version, mode, live, build))
    lock = None
    if args.deploy or args.wait_quiet:
        data_dir = data_dir_for(live, args.data_dir)
        lock = DeployLock((Path(data_dir) / "state" / LOCK_NAME) if data_dir else None, mode)
        taken = lock.acquire()
        if not taken.get("ok"):
            print("ОТКАЗ: %s" % taken.get("reason"), file=sys.stderr)
            report.step("Блокировка", False, taken.get("reason", ""))
            return 3
        print("Блокировка: %s" % taken.get("path"))
    try:
        if args.deploy:
            # 1.18.0 (B): прямая выкладка с --pause-roots — пауза до тишины, пуск после.
            paused_roots = None
            if getattr(args, "pause_roots", False):
                paused_roots = pause_live_roots(int(args.port), report)
                args.quiet_minutes = 2.0
            try:
                code = deploy(args, live, build, version, report)
            finally:
                if paused_roots is not None:
                    resume_live_roots(paused_roots, report)
        elif args.wait_quiet:
            code = wait_quiet_deploy(args, live, build, version, report)
        else:
            code = dry_run(args, live, build, version, report)
    finally:
        if lock is not None:
            lock.release()
    if args.json:
        payload = dict(report.payload)
        payload["steps"] = report.steps
        try:
            write_json(Path(args.json), payload)
        except OSError as exc:
            print("не записал итог: %s" % exc, file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
