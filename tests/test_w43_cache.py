# -*- coding: utf-8 -*-
"""Волна 43 (1.18.4): отпечаток без шума живой системы и stale-while-revalidate.

Проверяется без сети и моделей:

* файлы, которые живой сторож пишет каждый тик (``journal.jsonl``,
  ``model_guard.json``, ``question_gate.json``, ``supervision.json``,
  ``watchdog/*``), отпечаток НЕ меняют;
* смысловые файлы комнаты (``requests.json``, ``answers.json``, решения в
  ``importance.json``, план) отпечаток меняют; переписывание
  ``importance.json`` с теми же решениями, но новой отметкой времени — нет;
* служебный цикл сторожа моделей на заблокированной карточке
  (``model_override_set``/``reasoning_effort_set`` и перестановка модели)
  отпечаток не меняет, а смена модели активной карточки и реальные события —
  меняют;
* ``state.db`` профилей — по окну 15–30 с: запись/шум внутри окна кэш не
  сбрасывают, переход окна — сбрасывает, чужой профиль не влияет;
* stale-while-revalidate: прошлый ответ отдаётся мгновенно, пересчёт идёт в
  одном фоновом потоке без накладки, дольше 30 с старый ответ не живёт;
* действие пользователя (POST через ``dispatch``) сбрасывает кэш немедленно —
  ответ после действия не устаревший; read-only POST кэш не трогают;
* проба переноса ``tools/deploy_live.py`` держит порог 2,5 с.

    python -m unittest tests.test_w43_cache -v
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

import server.read_cache as read_cache        # noqa: E402
import server.routes_today as routes_today    # noqa: E402
import server.app as app_mod                  # noqa: E402
import deploy_live as dl                      # noqa: E402

ROOM_ID = "cafe"
RID = "t_0000cafe"


class TempCfg:
    """Минимальный конфиг с временными data/, state/ и hermes-home/."""

    def __init__(self, base: Path):
        self.root = base
        self.data_dir = base / "data"
        self.state_dir = self.data_dir / "state"
        self.sandbox = True
        self.hermes_home = self.data_dir / "hermes-home"
        self.room_state = self.state_dir / ROOM_ID
        self.room_state.mkdir(parents=True, exist_ok=True)
        self.hermes_home.mkdir(parents=True, exist_ok=True)

    def kanban_db(self, board: str) -> Path:
        return self.root / "kanban" / "boards" / str(board or "team") / "kanban.db"


def make_board(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, status TEXT, "
                "assignee TEXT, tenant TEXT, created_at INT, started_at INT, completed_at INT, "
                "model_override TEXT, provider_override TEXT, reasoning_effort TEXT, "
                "block_kind TEXT, consecutive_failures INT, current_run_id TEXT, session_id TEXT)")
    con.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT)")
    con.execute("CREATE TABLE task_comments (id INTEGER PRIMARY KEY, task_id TEXT, text TEXT)")
    con.execute("CREATE TABLE task_runs (id INTEGER PRIMARY KEY, task_id TEXT)")
    con.commit()
    return con


class FakeLog:
    def warning(self, *args, **kwargs):
        pass

    def error(self, *args, **kwargs):
        pass

    def info(self, *args, **kwargs):
        pass


class FingerprintNoiseTest(unittest.TestCase):
    def setUp(self):
        read_cache.invalidate()
        self.tmp = Path(tempfile.mkdtemp(prefix="w43-fp-"))
        self.cfg = TempCfg(self.tmp)
        self.con = make_board(self.cfg.kanban_db("team"))
        self.con.execute("INSERT INTO tasks (id, title, status, assignee, tenant, created_at) "
                         "VALUES ('t_root', 'Корень', 'working', 'p1', 'room:cafe', 1)")
        self.con.commit()
        self.room = {"id": ROOM_ID, "board": "team", "tenant": "room:cafe", "title": "Кофейня",
                     "orchestrator": "lead", "members": [{"profile": "p1", "role": "worker"}]}
        self.records = [{"root_id": "t_root"}]
        db = self.cfg.hermes_home / "profiles" / "p1" / "state.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        db.write_bytes(b"sqlite")
        self.profile_db = db

    def tearDown(self):
        self.con.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def mark(self):
        return read_cache.fingerprint(self.cfg, self.room, self.records, "team")

    def components(self):
        card_ids = [str(r.get("root_id") or "") for r in self.records]
        return {
            "board": read_cache.board_mark(self.cfg, "team", card_ids, tenant="room:cafe"),
            "files": read_cache._files_mark(self.cfg, ROOM_ID),
            "profiles": read_cache._profiles_mark(
                self.cfg, self.room, card_ids,
                read_cache._board_conn(self.cfg, "team")),
            "fp": self.mark(),
        }

    def test_components_unchanged_between_reads_without_edits(self):
        first = self.components()
        second = self.components()
        changed = [key for key in first if first[key] != second[key]]
        self.assertEqual(changed, [], "между двумя чтениями без правок меняться нечему")
        self.assertEqual(first["fp"], second["fp"])

    def test_live_watcher_files_do_not_change_fingerprint(self):
        before = self.mark()
        state = self.cfg.room_state
        (state / "journal.jsonl").write_text('{"id":"j_1","text":"шум"}\n', encoding="utf-8")
        (state / "model_guard.json").write_text('{"fixed": 500}', encoding="utf-8")
        (state / "question_gate.json").write_text('{"requests": {}}', encoding="utf-8")
        (state / "question_gate_log.jsonl").write_text("{}\n" * 20, encoding="utf-8")
        (state / "supervision.json").write_text('{"at": 1}', encoding="utf-8")
        (state / "worklog_digest.json").write_text('{"at": 1}', encoding="utf-8")
        (state / "model_fixups.json").write_text('{"at": 1}', encoding="utf-8")
        (state / "autonomy-journal.jsonl").write_text("{}\n", encoding="utf-8")
        (state / "watchdog").mkdir(exist_ok=True)
        (state / "watchdog" / "state.json").write_text('{"tick": 2}', encoding="utf-8")
        self.assertEqual(before, self.mark(),
                         "шум сторожа/журналов не должен сбрасывать отпечаток")

    def test_meaningful_files_change_fingerprint(self):
        before = self.mark()
        (self.cfg.room_state / "requests.json").write_text(
            json.dumps({"requests": {"t_root": {"title": "Корень"}}}), encoding="utf-8")
        after = self.mark()
        self.assertNotEqual(before, after, "новый запрос комнаты меняет ответ")
        (self.cfg.room_state / "importance.json").write_text(json.dumps({
            "requests": {RID: {"decisions": {"question|q1": {"decision": "yes"}},
                               "undone": {}, "queue": {"at": 10, "items": []}}},
            "updated_at": 10}), encoding="utf-8")
        with_decision = self.mark()
        self.assertNotEqual(after, with_decision, "решение руководителя меняет ответ")
        # тот же смысл, новые отметки времени — отпечаток прежний
        (self.cfg.room_state / "importance.json").write_text(json.dumps({
            "requests": {RID: {"decisions": {"question|q1": {"decision": "yes"}},
                               "undone": {}, "queue": {"at": 99, "items": []}}},
            "updated_at": 99}), encoding="utf-8")
        self.assertEqual(with_decision, self.mark(),
                         "перезапись importance.json без смены смысла — не сигнал")
        (self.cfg.room_state / "task_plans").mkdir(exist_ok=True)
        (self.cfg.room_state / "task_plans" / "t_root.json").write_text("{}", encoding="utf-8")
        self.assertNotEqual(with_decision, self.mark(), "план шагов входит в ответ")

    def test_blocked_card_model_churn_is_quiet(self):
        self.con.execute("INSERT INTO tasks (id, title, status, assignee, tenant, created_at, "
                         "model_override, provider_override, reasoning_effort, block_kind) "
                         "VALUES ('t_blk', 'Блок', 'blocked', 'p1', 'room:cafe', 2, "
                         "'m1', 'p_a', NULL, 'needs_input')")
        self.con.commit()
        before = self.mark()
        self.con.execute("UPDATE tasks SET model_override='m2', provider_override='p_b', "
                         "reasoning_effort='max' WHERE id='t_blk'")
        self.con.execute("INSERT INTO task_events (id, task_id, kind) "
                         "VALUES (1, 't_blk', 'model_override_set')")
        self.con.execute("INSERT INTO task_events (id, task_id, kind) "
                         "VALUES (2, 't_blk', 'reasoning_effort_set')")
        self.con.commit()
        self.assertEqual(before, self.mark(),
                         "служебный цикл сторожа на заблокированной карточке — шум")
        # настоящее событие меняет отпечаток
        self.con.execute("INSERT INTO task_events (id, task_id, kind) "
                         "VALUES (3, 't_blk', 'comment_added')")
        self.con.commit()
        self.assertNotEqual(before, self.mark())

    def test_active_card_model_change_visible(self):
        before = self.mark()
        self.con.execute("UPDATE tasks SET model_override='m9' WHERE id='t_root'")
        self.con.commit()
        self.assertNotEqual(before, self.mark(),
                            "модель активной карточки на экране важна")

    def test_state_db_noise_does_not_reset_cache(self):
        self.assertTrue(15.0 <= read_cache.STATE_DB_WINDOW_S <= 30.0)
        before = self.mark()
        time.sleep(0.01)
        self.profile_db.write_bytes(b"sqlite" + b" noise" * 1000)
        self.assertEqual(before, self.mark(),
                         "шум в state.db внутри окна не должен сбрасывать отпечаток")
        # сдвиг окна (реальное изменение той же грубой гранулярности) — сигнал
        stamp = time.time() + read_cache.STATE_DB_WINDOW_S * 2
        os.utime(self.profile_db, (stamp, stamp))
        self.assertNotEqual(before, self.mark(),
                            "переход окна state.db подхватывается, а не игнорируется")

    def test_unrelated_profile_state_db_not_included(self):
        before = self.mark()
        stranger = self.cfg.hermes_home / "profiles" / "stranger" / "state.db"
        stranger.parent.mkdir(parents=True, exist_ok=True)
        stranger.write_bytes(b"sqlite")
        stamp = time.time() + read_cache.STATE_DB_WINDOW_S * 2
        os.utime(stranger, (stamp, stamp))
        self.assertEqual(before, self.mark(),
                         "шум чужого профиля не должен сбрасывать кэш комнаты")


class SwrTest(unittest.TestCase):
    def setUp(self):
        read_cache.invalidate()
        read_cache.wait_idle(2.0)

    def tearDown(self):
        read_cache.wait_idle(2.0)

    def test_lookup_stale_and_epoch_guard(self):
        mark = "m1"
        read_cache.store("today_waiting", ROOM_ID, mark, {"x": 1})
        self.assertIsNone(read_cache.lookup("today_waiting", ROOM_ID, "m2", ttl=120))
        self.assertEqual(read_cache.lookup_stale("today_waiting", ROOM_ID, max_age=30), {"x": 1})
        time.sleep(0.02)
        self.assertIsNone(read_cache.lookup_stale("today_waiting", ROOM_ID, max_age=0.01))
        old_epoch = read_cache.epoch()
        read_cache.invalidate()
        read_cache.store("today_waiting", ROOM_ID, "m3", {"x": 2}, epoch=old_epoch)
        self.assertIsNone(read_cache.lookup("today_waiting", ROOM_ID, "m3", ttl=120),
                          "старая фоновая задача не должна писать после действия")

    def test_single_worker_dedupe_and_skips_after_invalidate(self):
        import threading as _threading
        calls = {"n": 0, "target": 0}
        started = _threading.Event()

        def slow():
            calls["n"] += 1
            started.set()
            time.sleep(0.2)

        def target():
            calls["target"] += 1

        self.assertTrue(read_cache.schedule("w43-slow", slow))
        self.assertTrue(started.wait(2.0), "фоновый поток не запустился")
        self.assertFalse(read_cache.schedule("w43-slow", slow), "ключ не дублируется")
        self.assertTrue(read_cache.schedule("w43-target", target))
        read_cache.invalidate()              # действие:目标任务 уже неактуальна
        self.assertTrue(read_cache.wait_idle(3.0))
        self.assertEqual(calls["n"], 1, "фоновая задача выполнена ровно один раз")
        self.assertEqual(calls["target"], 0,
                         "задача, поставленная до действия, не должна выполняться")
        read_cache.schedule("w43-target2", target)
        self.assertTrue(read_cache.wait_idle(3.0))
        self.assertEqual(calls["target"], 1)

    def test_swr_constants_and_wait_idle(self):
        self.assertLessEqual(read_cache.SWR_MAX_S, 30.0)
        flag = {"done": False}

        def job():
            time.sleep(0.05)
            flag["done"] = True

        read_cache.schedule("w43-wait", job)
        self.assertTrue(read_cache.wait_idle(2.0))
        self.assertTrue(flag["done"])


class FakeTodayApp:
    """Мини-приложение для h_today/dispatch без сети и доски."""

    def __init__(self, cfg, build, room, records):
        self.cfg = cfg
        self.board = "team"
        self.log = FakeLog()
        self.room = room
        self.records = records
        self.build = build
        self.cache = {}
        self.invalidated = 0
        setattr(self, "__today_cache", self.cache)
        self._invalidate_read_cache = types.MethodType(
            routes_today.TodayRoutes._invalidate_read_cache, self)

    def _rooms(self, include_archived=False):
        return [self.room]

    def _records(self, room_id, quiet=False):
        return self.records

    def mod(self, name):
        return SimpleNamespace(CACHE_TTL_S=10.0, last_visit=lambda cfg: 100,
                               build=lambda sources, last_visit_at=None, now=None:
                               self.build(sources, last_visit_at, now))

    def engine(self):
        return contextlib.nullcontext()

    def _today_cache(self):
        return self.cache

    def _today_mark(self, rooms):
        return routes_today.TodayRoutes._today_mark(self, rooms)


class TodaySwrTest(unittest.TestCase):
    def setUp(self):
        read_cache.invalidate()
        self.tmp = Path(tempfile.mkdtemp(prefix="w43-swr-"))
        self.cfg = TempCfg(self.tmp)
        self.con = make_board(self.cfg.kanban_db("team"))
        self.con.execute("INSERT INTO tasks (id, title, status, tenant, created_at) "
                         "VALUES ('t_root', 'Корень', 'working', 'room:cafe', 1)")
        self.con.commit()
        self.room = {"id": ROOM_ID, "board": "team", "tenant": "room:cafe", "title": "Кофейня"}
        self.records = [{"root_id": "t_root"}]
        self.app = None
        self.builds = {"n": 0}
        self.slow = 0.0

    def tearDown(self):
        read_cache.wait_idle(3.0)
        self.con.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_app(self):
        def build(sources, last_visit_at=None, now=None):
            if self.slow:
                time.sleep(self.slow)
            self.builds["n"] += 1
            return {"needs": [], "builds": self.builds["n"]}

        self.app = FakeTodayApp(self.cfg, build, self.room, self.records)
        return self.app

    def _call(self):
        return routes_today.TodayRoutes.h_today(self.app, {}, {})

    def test_stale_served_instantly_and_rebuilt_in_background(self):
        self._make_app()
        self.slow = 0.25
        code, payload, _ = self._call()
        self.assertEqual(code, 200)
        self.assertEqual(payload["builds"], 1)
        # данные изменились (новый файл состояния) — отпечаток другой
        (self.cfg.room_state / "answers.json").write_text("{}", encoding="utf-8")
        started = time.monotonic()
        code, stale, _ = self._call()
        spent = time.monotonic() - started
        self.assertEqual(code, 200)
        self.assertEqual(stale["builds"], 1, "отдан прошлый ответ, а не пересборка")
        self.assertLess(spent, 0.2, "устаревший ответ обязан отдаваться мгновенно")
        self.assertTrue(read_cache.wait_idle(5.0), "фоновый пересчёт не завершился")
        code, fresh, _ = self._call()
        self.assertEqual(fresh["builds"], 2)

    def test_stale_older_than_30s_rebuilds_synchronously(self):
        self._make_app()
        self._call()
        # состариваем запись кэша больше предела устаревания
        key = next(iter(self.app.cache))
        _ts, payload = self.app.cache[key]
        self.app.cache[key] = (time.monotonic() - read_cache.SWR_MAX_S - 5, payload)
        (self.cfg.room_state / "answers.json").write_text("{}", encoding="utf-8")
        code, fresh, _ = self._call()
        self.assertEqual(fresh["builds"], 2,
                         "старше 30 с прошлый ответ не отдаётся — только свежий")

    def test_action_invalidates_cache_immediately(self):
        self._make_app()
        self._call()
        (self.cfg.room_state / "answers.json").write_text("{}", encoding="utf-8")
        self.assertIsNotNone(self._call()[1])
        # эмулируем действие через dispatch: обработчик + сброс кэша
        before_epoch = read_cache.epoch()

        def fake_action(query, body):
            return {"ok": True}

        app = self.app

        class DispatchApp(FakeTodayApp):
            def h_fake_action(self, query, body):
                return fake_action(query, body)

        app.__class__ = DispatchApp
        with mock.patch.object(app_mod, "ROUTES",
                               [("POST", re.compile(r"/api/fake/action"), "h_fake_action")]):
            code, result, _hdr = app_mod.App.dispatch(app, "POST", "/api/fake/action", {}, {})
        self.assertEqual(code, 200)
        self.assertGreater(read_cache.epoch(), before_epoch, "действие должно сбросить кэш")
        self.assertEqual(app.cache, {}, "кэш «Сегодня» очищен действием")
        code, fresh, _ = self._call()
        self.assertEqual(fresh["builds"], 2,
                         "после действия отдаётся свежий ответ, а не устаревший")

    def test_readonly_post_does_not_invalidate(self):
        self._make_app()
        app = self.app
        calls = {"n": 0}
        original = app._invalidate_read_cache

        def counted(*args, **kwargs):
            calls["n"] += 1
            return original(*args, **kwargs)

        app._invalidate_read_cache = counted

        class DispatchApp(FakeTodayApp):
            def h_log(self, query, body):
                return {"ok": True}

            def h_action(self, query, body):
                return {"ok": True}

        app.__class__ = DispatchApp
        with mock.patch.object(app_mod, "ROUTES", [
                ("POST", re.compile(r"/api/client/log"), "h_log"),
                ("POST", re.compile(r"/api/requests/t_x/actions"), "h_action")]):
            app_mod.App.dispatch(app, "POST", "/api/client/log", {}, {})
            self.assertEqual(calls["n"], 0, "read-only POST не сбрасывает кэш")
            app_mod.App.dispatch(app, "POST", "/api/requests/t_x/actions", {}, {})
            self.assertEqual(calls["n"], 1, "действие сбрасывает кэш")

    def test_deploy_probe_threshold_stays_2_5(self):
        self.assertEqual(dl.TODAY_WARM_LIMIT_S, 2.5)


if __name__ == "__main__":
    unittest.main()
