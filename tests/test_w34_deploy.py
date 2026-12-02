# -*- coding: utf-8 -*-
"""Песочница для tools/deploy_live.py: «тихо» / «не тихо» / перенос / откат.

Боевой сервер и боевое дерево не участвуют: временное дерево, фейковая доска и
свой порт 9190. Сервер в песочнице — заглушка с теми же адресами, что у продукта;
сторож и остановка — тоже заглушки, но с тем же контрактом (pid-файл, порт).

    python -m unittest tests.test_w34_deploy -v
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import deploy_live as dl  # noqa: E402

PORT = 9190

STUB_SERVER = r'''# -*- coding: utf-8 -*-
"""Заглушка сервера песочницы: те же адреса, что у продукта, и флаг регрессии."""
import argparse, json, os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ROOM, RID = "cafe", "r1"

def version():
    try:
        return (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "0"

def mode():
    try:
        return (ROOT / "stub-mode.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return "ok"

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, payload):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/")
        bad = mode() == "regress"
        if path == "/api/health":
            return self._send(200, {"ok": True, "app": {"name": "team-room", "version": version()},
                                    "engine": {"db": str(ROOT / "data" / "kanban.db")}})
        if path == "/api/rooms":
            return self._send(200, {"rooms": [{"id": ROOM, "title": "Кофейня"}]})
        if path == "/api/rooms/%s/requests" % ROOM:
            return self._send(200, {"items": [{"id": RID, "title": "Учебная задача",
                                               "status": "working", "needs_you": True}]})
        if path == "/api/rooms/%s/backlog" % ROOM:
            if bad:
                return self._send(503, {"error": "искусственная регрессия"})
            return self._send(200, {"items": [{"id": "b1"}, {"id": "b2"}]})
        if path == "/api/requests/%s" % RID:
            status = "proposed" if bad else "accepted"
            return self._send(200, {"id": RID, "status": "working", "needs_you": True,
                                    "decisions": [{"id": "d1", "text": "решение", "status": status}]})
        return self._send(200, {"ok": True})

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9090)
    args = ap.parse_args()
    ThreadingHTTPServer(("127.0.0.1", args.port), H).serve_forever()
'''

STUB_GUARD = r'''# -*- coding: utf-8 -*-
"""Заглушка сторожа: поднять сервер песочницы и записать pid-файл."""
import argparse, os, subprocess, sys, time, urllib.request
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--project-root", default=".")
ap.add_argument("--port", type=int, default=9090)
ap.add_argument("--hermes-home", default=None)
args = ap.parse_args()
root = Path(args.project_root).resolve()
run = root / "data" / "run"
run.mkdir(parents=True, exist_ok=True)

def alive(port):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/health" % port, timeout=1) as r:
            return r.status == 200
    except Exception:
        return False

if not alive(args.port):
    flags = 0
    if os.name == "nt":
        flags = 0x00000008 | 0x00000200
    proc = subprocess.Popen([sys.executable, str(root / "sandbox_server.py"), "--port", str(args.port)],
                            cwd=str(root), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=flags)
    (run / ("app-%d.pid" % args.port)).write_text("%d\n" % proc.pid, encoding="utf-8")
    deadline = time.time() + 20
    while time.time() < deadline and not alive(args.port):
        time.sleep(0.2)
print("сервер песочницы поднят")
'''

STUB_STOP = r'''# -*- coding: utf-8 -*-
"""Заглушка остановки: только PID из pid-файла своего порта."""
import argparse, os, time
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--port", action="append", type=int, default=None)
args = ap.parse_args()
ports = args.port or [9090]
root = Path(__file__).resolve().parent.parent
run = root / "data" / "run"
for port in ports:
    if not run.is_dir():
        continue
    for path in run.glob("*-%d.pid" % port):
        try:
            pid = int(path.read_text(encoding="utf-8").strip().split()[0])
        except (OSError, ValueError, IndexError):
            continue
        try:
            os.kill(pid, 9)
        except OSError:
            pass
        try:
            path.unlink()
        except OSError:
            pass
print("остановлено")
'''


def make_db(path: Path, running: int = 0, ready: int = 0, live_runs: int = 0,
            stale_runs: int = 0, triage: int = 0, todo_ready: int = 0,
            todo_blocked: int = 0, recent_done: int = 0,
            recent_age_s: int = 30) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, status TEXT, "
                     "assignee TEXT, created_at INTEGER, started_at INTEGER, "
                     "completed_at INTEGER, worker_started_at INTEGER, last_heartbeat_at INTEGER)")
        conn.execute("CREATE TABLE task_runs (id TEXT, task_id TEXT, status TEXT, outcome TEXT, "
                     "started_at INTEGER, ended_at INTEGER)")
        conn.execute("CREATE TABLE task_links (parent_id TEXT, child_id TEXT, "
                     "PRIMARY KEY (parent_id, child_id))")
        now = int(time.time())
        counter = {"n": 0}

        def add(status, assignee="agent", created=None, completed=None):
            counter["n"] += 1
            task_id = "t%d" % counter["n"]
            conn.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?)",
                         (task_id, "карточка", status, assignee,
                          now - 3600 if created is None else int(created),
                          None, completed, None, None))
            return task_id

        for _ in range(3):
            add("done")
        for _ in range(running):
            add("running")
        for _ in range(ready):
            add("ready")
        for _ in range(triage):
            add("triage", assignee="")
        for _ in range(todo_ready):
            parent = add("done")
            child = add("todo")
            conn.execute("INSERT INTO task_links VALUES (?,?)", (parent, child))
        for _ in range(todo_blocked):
            parent = add("blocked", assignee="")
            child = add("todo")
            conn.execute("INSERT INTO task_links VALUES (?,?)", (parent, child))
        for _ in range(recent_done):
            add("done", completed=now - recent_age_s)
        old = now - 48 * 3600
        fresh = now
        for i in range(live_runs):
            conn.execute("INSERT INTO task_runs VALUES (?,?,?,?,?,?)",
                         ("run-l%d" % i, "t1", "running", None, fresh, None))
        for i in range(stale_runs):
            conn.execute("INSERT INTO task_runs VALUES (?,?,?,?,?,?)",
                         ("run-s%d" % i, "t1", "running", None, old, None))
        conn.commit()
    finally:
        conn.close()


class QuietTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="w34g-quiet-"))
        self.db = self.tmp / "kanban.db"
        self.state = self.tmp / "deploy-quiet.json"

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_busy(self):
        make_db(self.db, running=1)
        result = dl.check_quiet(PORT, db=str(self.db), state_path=self.state, minutes=10)
        self.assertEqual(result["state"], dl.QUIET_BUSY)
        self.assertFalse(result["ok"])
        self.assertEqual(result["counts"]["cards"], 1)

    def test_ready_blocks(self):
        make_db(self.db, ready=1)
        result = dl.check_quiet(PORT, db=str(self.db), state_path=self.state)
        self.assertEqual(result["state"], dl.QUIET_BUSY)

    def test_live_worker_blocks(self):
        make_db(self.db, live_runs=1)
        result = dl.check_quiet(PORT, db=str(self.db), state_path=self.state)
        self.assertEqual(result["state"], dl.QUIET_BUSY)

    def test_stale_worker_does_not_block(self):
        make_db(self.db, stale_runs=1)
        result = dl.check_quiet(PORT, db=str(self.db), state_path=self.state, minutes=0)
        self.assertEqual(result["state"], dl.QUIET_CONFIRMED)
        self.assertEqual(result["counts"]["stale_runs"], 1)

    def test_recent_card_blocks_but_window_is_configurable(self):
        make_db(self.db, recent_done=1, recent_age_s=30)
        result = dl.check_quiet(PORT, db=str(self.db), state_path=self.state, minutes=0)
        self.assertEqual(result["state"], dl.QUIET_BUSY)
        self.assertEqual(result["counts"]["recent"], 1)
        self.assertIn("свежих карточек 1", result["reason"])
        old = dl.check_quiet(PORT, db=str(self.db), state_path=self.state, minutes=0,
                             recent_minutes=0)
        self.assertEqual(old["state"], dl.QUIET_CONFIRMED)

    def test_todo_with_assignee_and_done_parents_blocks(self):
        make_db(self.db, todo_ready=1)
        result = dl.check_quiet(PORT, db=str(self.db), state_path=self.state, minutes=0)
        self.assertEqual(result["state"], dl.QUIET_BUSY)
        self.assertEqual(result["counts"]["todo_ready"], 1)

    def test_todo_with_open_parent_is_not_active(self):
        make_db(self.db, todo_blocked=1)
        result = dl.check_quiet(PORT, db=str(self.db), state_path=self.state, minutes=0)
        self.assertEqual(result["counts"]["todo_ready"], 0)
        self.assertEqual(result["state"], dl.QUIET_CONFIRMED)

    def test_triage_blocks(self):
        make_db(self.db, triage=1)
        result = dl.check_quiet(PORT, db=str(self.db), state_path=self.state, minutes=0)
        self.assertEqual(result["state"], dl.QUIET_BUSY)
        self.assertEqual(result["counts"]["triage"], 1)

    def test_blocked_and_done_do_not_block(self):
        make_db(self.db, todo_blocked=1)
        result = dl.check_quiet(PORT, db=str(self.db), state_path=self.state, minutes=0)
        self.assertEqual(result["state"], dl.QUIET_CONFIRMED)

    def test_junk_timestamps_do_not_block(self):
        make_db(self.db)
        conn = sqlite3.connect(str(self.db))
        try:
            conn.execute("UPDATE tasks SET worker_started_at='|179618739278', "
                         "last_heartbeat_at='1796187392' WHERE id='t1'")
            conn.commit()
        finally:
            conn.close()
        result = dl.check_quiet(PORT, db=str(self.db), state_path=self.state, minutes=0)
        self.assertEqual(result["counts"]["recent"], 0,
                         "битое время вида |179618739278 (мс) не должно считаться свежим")
        self.assertEqual(result["state"], dl.QUIET_CONFIRMED)
        self.assertAlmostEqual(dl.epoch_seconds("|179618739278"), 179618739.278)
        self.assertAlmostEqual(dl.epoch_seconds(1796187392780), 1796187392.78)

    def test_state_file_lives_in_data_dir_not_near_board(self):
        import shutil
        make_db(self.db)
        data = self.tmp / "app-data"
        result = dl.check_quiet(PORT, db=str(self.db), data_dir=data, minutes=0)
        self.assertEqual(result["state"], dl.QUIET_CONFIRMED)
        self.assertTrue((data / "state" / "deploy-quiet.json").is_file())
        self.assertFalse((self.db.parent / "state").exists(),
                         "состояние не должно писаться рядом с доской Hermes")
        shutil.rmtree(data, ignore_errors=True)

    def test_dwell(self):
        make_db(self.db)
        first = dl.check_quiet(PORT, db=str(self.db), state_path=self.state, minutes=10,
                               now=100000.0, recent_minutes=0)
        self.assertEqual(first["state"], dl.QUIET_STARTED)
        later = dl.check_quiet(PORT, db=str(self.db), state_path=self.state, minutes=10,
                               now=100000.0 + 601, recent_minutes=0)
        self.assertEqual(later["state"], dl.QUIET_CONFIRMED)
        self.assertTrue(later["ok"])

    def test_all_boards_checked(self):
        second = self.tmp / "second.db"
        make_db(self.db)
        make_db(second, running=1)
        result = dl.check_quiet(PORT, dbs=[str(self.db), str(second)],
                                state_path=self.state, minutes=0)
        self.assertEqual(result["state"], dl.QUIET_BUSY)
        self.assertEqual(len(result["boards"]), 2)

    def test_busy_resets_dwell(self):
        make_db(self.db)
        dl.check_quiet(PORT, db=str(self.db), state_path=self.state, minutes=10,
                       now=100000.0, recent_minutes=0)
        make_db(self.db, running=1)
        dl.check_quiet(PORT, db=str(self.db), state_path=self.state, minutes=10,
                       now=100400.0, recent_minutes=0)
        make_db(self.db)
        again = dl.check_quiet(PORT, db=str(self.db), state_path=self.state, minutes=10,
                               now=100800.0, recent_minutes=0)
        self.assertEqual(again["state"], dl.QUIET_STARTED)
        self.assertEqual(again["quiet_seconds"], 0)


class CompareTests(unittest.TestCase):
    def base(self):
        return {"source": "http", "board": {"total": 5, "done": 3},
                "rooms": {"cafe": {"requests": 2, "needs_you": 1, "backlog": 4}},
                "decisions": {"r1": {"d1": "accepted", "d2": "proposed"}}}

    def test_no_change(self):
        result = dl.compare_baseline(self.base(), self.base())
        self.assertTrue(result["ok"])
        self.assertEqual(result["degraded"], [])

    def test_accepted_became_proposed(self):
        after = self.base()
        after["decisions"] = {"r1": {"d1": "proposed", "d2": "proposed"}}
        result = dl.compare_baseline(self.base(), after)
        self.assertFalse(result["ok"])
        self.assertIn("accepted → proposed", result["degraded"][0])

    def test_missing_decision_is_note_not_rollback(self):
        after = self.base()
        after["decisions"] = {"r1": {"d2": "proposed"}}
        result = dl.compare_baseline(self.base(), after)
        self.assertTrue(result["ok"])
        self.assertTrue(any("не найдено" in note for note in result["notes"]))

    def test_manifest_file_wins(self):
        tmp = Path(tempfile.mkdtemp(prefix="w34g-man-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        (tmp / "server").mkdir()
        (tmp / "server" / "app.py").write_text("x", encoding="utf-8")
        (tmp / "лишний.txt").write_text("x", encoding="utf-8")
        (tmp / "RELEASE-MANIFEST.json").write_text('["server/app.py"]', encoding="utf-8")
        self.assertEqual(dl.release_manifest(tmp), ["server/app.py"])


class DefaultsTests(unittest.TestCase):
    def test_backup_and_vault_derived_from_hermes_root(self):
        # Корень установки — папка с именем «Hermes» выше боевого дерева. Строим
        # его сами: проверка не зависит от того, где лежит рабочая копия.
        base = Path(tempfile.mkdtemp(prefix="w34g-defaults-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(base, ignore_errors=True))
        install = base / "Hermes"
        live = install / "Team" / "team-room"
        self.assertEqual(dl.default_backup_root(live).as_posix(),
                         (install / "Backups").as_posix())
        self.assertEqual(dl.default_vault_dir(live).as_posix(),
                         (install / "Vault").as_posix())
        other = Path("C:/work/room")           # выше нет папки «Hermes»
        self.assertEqual(dl.default_backup_root(other).as_posix(),
                         (other.parent / "Backups").as_posix())
        self.assertIsNone(dl.default_vault_dir(other))


class DeployTests(unittest.TestCase):
    """Перенос и откат целиком: временное «боевое» дерево, заглушки, порт 9090."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="w34g-deploy-"))
        self.live = self.tmp / "live"
        self.build = self.tmp / "build"
        self.backups = self.tmp / "backups"
        self.vault = self.tmp / "vault"
        self.db = self.live / "data" / "kanban.db"
        for root in (self.live, self.build):
            (root / "tools").mkdir(parents=True)
            (root / "server").mkdir(parents=True)
            (root / "desktop-plugin").mkdir(parents=True)
        (self.live / "sandbox_server.py").write_text(STUB_SERVER, encoding="utf-8")
        (self.live / "VERSION").write_text("1.10.0\n", encoding="utf-8")
        (self.live / "server" / "app.py").write_text("# заглушка\n", encoding="utf-8")
        (self.live / "stub-mode.txt").write_text("ok", encoding="utf-8")
        (self.live / "tools" / "team_room_guard.py").write_text(STUB_GUARD, encoding="utf-8")
        (self.live / "tools" / "stop_team_room.py").write_text(STUB_STOP, encoding="utf-8")
        (self.live / "desktop-plugin" / "plugin.js").write_text("// old\n", encoding="utf-8")
        make_db(self.db)
        self.addCleanup(self._stop)
        self.addCleanup(self._cleanup)
        self.assertFalse(dl.port_open(PORT),
                         "порт %d занят другим процессом — остановите его перед тестом" % PORT)

    def _cleanup(self):
        import shutil
        self._stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _stop(self):
        try:
            subprocess.run([sys.executable, str(self.live / "tools" / "stop_team_room.py"),
                            "--port", str(PORT)], cwd=str(self.live), timeout=30,
                           capture_output=True)
        except Exception:  # noqa: BLE001
            pass

    def _make_build(self, mode: str = "ok", version: str = "1.11.0") -> None:
        import shutil
        shutil.copy2(self.live / "sandbox_server.py", self.build / "sandbox_server.py")
        shutil.copy2(self.live / "tools" / "team_room_guard.py", self.build / "tools" / "team_room_guard.py")
        shutil.copy2(self.live / "tools" / "stop_team_room.py", self.build / "tools" / "stop_team_room.py")
        (self.build / "VERSION").write_text(version + "\n", encoding="utf-8")
        (self.build / "server" / "app.py").write_text("# новая версия\n", encoding="utf-8")
        (self.build / "stub-mode.txt").write_text(mode, encoding="utf-8")
        (self.build / "desktop-plugin" / "plugin.js").write_text("// new\n", encoding="utf-8")
        (self.build / "data").mkdir(exist_ok=True)
        (self.build / "data" / "не-копировать.txt").write_text("данные сборки", encoding="utf-8")

    def _start_old(self) -> None:
        subprocess.run([sys.executable, str(self.live / "tools" / "team_room_guard.py"),
                        "--project-root", str(self.live), "--port", str(PORT)],
                       cwd=str(self.live), timeout=60, capture_output=True)
        self.assertEqual(dl.health_version(PORT), "1.10.0")

    def _argv(self, *extra: str) -> list[str]:
        return ["--port", str(PORT), "--live-root", str(self.live), "--build-root", str(self.build),
                "--backup-root", str(self.backups), "--vault-dir", str(self.vault),
                "--data-dir", str(self.live / "data"), "--wait", "30", "--quiet-minutes", "0",
                *extra]

    def test_manifest_skips_data(self):
        self._make_build()
        manifest = dl.release_manifest(self.build)
        self.assertIn("server/app.py", manifest)
        self.assertNotIn("data/не-копировать.txt", manifest)
        self.assertTrue(manifest)

    def test_deploy_success(self):
        self._make_build("ok")
        self._start_old()
        code = dl.main(self._argv("--deploy"))
        self.assertEqual(code, 0, "перенос должен пройти целиком")
        self.assertEqual(dl.health_version(PORT), "1.11.0")
        self.assertTrue((self.live / "data" / "kanban.db").is_file(), "данные не должны исчезнуть")
        backups = list(self.backups.glob("team-room-live-pre-1.11.0-*"))
        self.assertEqual(len(backups), 1)
        self.assertTrue((backups[0] / "baseline-pre-1.11.0.json").is_file())
        self.assertTrue((backups[0] / "code" / "VERSION").is_file())
        self.assertTrue((backups[0] / "data" / "kanban.db").is_file(),
                        "данные должны быть в бэкапе ровно один раз")
        self.assertFalse((backups[0] / "code" / "data").exists(),
                         "в копии кода данных быть не должно — иначе две копии")
        self.assertFalse((self.live / "data" / "state" / "deploy.lock").exists(),
                         "блокировка должна сниматься после переноса")
        self.assertTrue((self.live / "data" / "state" / "deploy-quiet.json").is_file(),
                        "состояние «тихо» — в данных приложения")
        journal = self.vault / "Projects" / "Developer" / "Team-Room" / "Перенос-1.11.0.md"
        self.assertTrue(journal.is_file())
        self.assertIn("перенос выполнен", journal.read_text(encoding="utf-8"))

    def test_rollback_on_regression(self):
        self._make_build("regress")
        self._start_old()
        code = dl.main(self._argv("--deploy"))
        self.assertEqual(code, 4, "при регрессии решений должен быть откат")
        self.assertEqual(dl.health_version(PORT), "1.10.0", "после отката — старая версия")
        journal = self.vault / "Projects" / "Developer" / "Team-Room" / "Перенос-1.11.0.md"
        text = journal.read_text(encoding="utf-8")
        self.assertIn("Откат", text)
        self.assertIn("accepted → proposed", text)

    def test_deploy_requires_explicit_paths(self):
        code = dl.main(["--deploy", "--port", str(PORT)])
        self.assertEqual(code, 3)

    def test_check_quiet_cli_writes_state_into_data_dir(self):
        board = self.tmp / "hermes-kanban" / "kanban.db"
        make_db(board)
        code = dl.main(["--check-quiet", "--port", str(PORT), "--db", str(board),
                        "--data-dir", str(self.live / "data"), "--quiet-minutes", "0"])
        self.assertEqual(code, 0)
        self.assertTrue((self.live / "data" / "state" / "deploy-quiet.json").is_file())
        self.assertFalse((board.parent / "state").exists(),
                         "рядом с доской Hermes ничего не пишем")

    def test_dry_run_changes_nothing(self):
        self._make_build("ok")
        self._start_old()
        code = dl.main(self._argv("--dry-run"))
        self.assertEqual(code, 0)
        self.assertEqual(dl.health_version(PORT), "1.10.0")
        self.assertFalse(self.backups.exists())

    def test_default_mode_changes_nothing(self):
        self._make_build("ok")
        self._start_old()
        code = dl.main(self._argv())  # без режима — безопасный пробный прогон
        self.assertEqual(code, 0)
        self.assertEqual(dl.health_version(PORT), "1.10.0")
        self.assertFalse(self.backups.exists())
        self.assertFalse((self.live / "data" / "state").exists(),
                         "по умолчанию не должно появиться даже состояние «тихо»")

    def test_lock_refuses_second_run(self):
        self._make_build("ok")
        self._start_old()
        lock = self.live / "data" / "state" / "deploy.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(json.dumps({"pid": os.getpid(), "at": "сейчас", "mode": "перенос"}),
                        encoding="utf-8")
        code = dl.main(self._argv("--deploy"))
        self.assertEqual(code, 3, "второй запуск при живой блокировке — отказ")
        self.assertEqual(dl.health_version(PORT), "1.10.0")
        self.assertFalse(self.backups.exists())
        self.assertTrue(lock.is_file(), "чужую живую блокировку не снимаем")

    def test_stale_lock_is_taken(self):
        self._make_build("ok")
        self._start_old()
        lock = self.live / "data" / "state" / "deploy.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(json.dumps({"pid": 999999, "at": "давно", "mode": "перенос"}),
                        encoding="utf-8")
        code = dl.main(self._argv("--deploy"))
        self.assertEqual(code, 0, "брошенная блокировка мёртвого PID не должна мешать")
        self.assertEqual(dl.health_version(PORT), "1.11.0")
        self.assertFalse(lock.exists())

    def test_wait_quiet_timeout_changes_nothing(self):
        self._make_build("ok")
        self._start_old()
        make_db(self.db, running=1)
        code = dl.main(self._argv("--wait-quiet", "--max-wait-min", "0.02",
                                  "--poll-seconds", "0.2"))
        self.assertEqual(code, dl.RC_WAIT_TIMEOUT, "не дождался — свой код, без действий")
        self.assertEqual(dl.health_version(PORT), "1.10.0")
        self.assertFalse(self.backups.exists(), "до тишины никаких бэкапов и копирования")
        self.assertFalse((self.live / "data" / "state" / "deploy.lock").exists())

    def test_wait_quiet_then_deploy(self):
        self._make_build("ok")
        self._start_old()
        code = dl.main(self._argv("--wait-quiet", "--max-wait-min", "1",
                                  "--poll-seconds", "0.2"))
        self.assertEqual(code, 0, "дождался тишины — сразу перенос")
        self.assertEqual(dl.health_version(PORT), "1.11.0")
        self.assertTrue(list(self.backups.glob("team-room-live-pre-1.11.0-*")))


if __name__ == "__main__":
    unittest.main()
