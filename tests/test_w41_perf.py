# -*- coding: utf-8 -*-
"""Волна 41 (1.18.2): скорость /api/today и детали задачи.

Проверяется без сети и моделей:
* кэш чтения по отпечатку: свой TTL, отпечаток учитывает карточки комнаты
  (tenant) и настройки комнаты, а не только корни реестра;
* ``App._detail`` отдаёт собранную деталь из кэша по отпечатку и возвращает копию;
* план задачи: лента разбирается один раз, ключ сравнения кэшируется;
* ТЗ: открытые пункты не пересобирают план, если он уже есть в детали;
* расход: сессии одного state.db читаются одним запросом, строки доски кэшируются;
* описания критичных пунктов: обход папки ограничен и кэшируется;
* /api/today: «ждёт вас» и собранный ответ кэшируются по отпечатку данных;
* deploy_live: проба скорости /api/today с прогревом и одним повтором;
* деталь задачи: разбивка расхода не падает с NameError (`rid`).

    python -m unittest tests.test_w41_perf -v
"""
from __future__ import annotations

import contextlib
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

import server.read_cache as read_cache          # noqa: E402
import server.task_plan as task_plan            # noqa: E402
import server.task_spec as task_spec            # noqa: E402
import server.usage as usage_mod                # noqa: E402
import server.spend_full as spend_full          # noqa: E402
import server.plain_language as plain           # noqa: E402
import server.routes_today as routes_today      # noqa: E402
import server.routes_read as routes_read        # noqa: E402
import deploy_live as dl                        # noqa: E402

RID = "t_0000cafe"
ROOM_ID = "cafe"


class TempCfg:
    """Минимальный конфиг: каталоги состояния и база доски во временной папке."""

    def __init__(self, base: Path):
        self.root = base
        self.data_dir = base / "data"
        self.state_dir = self.data_dir / "state"
        self.sandbox = True
        (self.state_dir / ROOM_ID).mkdir(parents=True, exist_ok=True)
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def kanban_db(self, board: str) -> Path:
        return self.root / "kanban" / "boards" / str(board or "team") / "kanban.db"


def make_board(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, status TEXT, "
                "assignee TEXT, tenant TEXT, created_at INT, started_at INT, completed_at INT, "
                "model_override TEXT, provider_override TEXT, reasoning_effort TEXT, "
                "block_kind TEXT, consecutive_failures INT, current_run_id TEXT, session_id TEXT)")
    con.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, "
                "payload TEXT)")
    con.execute("CREATE TABLE task_comments (id INTEGER PRIMARY KEY, task_id TEXT, text TEXT)")
    con.execute("CREATE TABLE task_runs (id INTEGER PRIMARY KEY, task_id TEXT, status TEXT, "
                "outcome TEXT, started_at INT, ended_at INT, metadata TEXT)")
    con.execute("CREATE TABLE task_links (parent_id TEXT, child_id TEXT)")
    con.commit()
    return con


class ReadCacheFingerprintTest(unittest.TestCase):
    def setUp(self):
        read_cache.invalidate()
        self.tmp = tempfile.mkdtemp(prefix="w41-rc-")
        self.cfg = TempCfg(Path(self.tmp))
        self.con = make_board(self.cfg.kanban_db("team"))
        self.con.execute("INSERT INTO tasks (id, title, status, tenant, created_at) "
                         "VALUES ('t_root', 'Корень', 'working', 'room:cafe', 1)")
        self.con.execute("INSERT INTO tasks (id, title, status, tenant, created_at) "
                         "VALUES ('t_child', 'Подзадача', 'todo', 'room:cafe', 2)")
        self.con.execute("INSERT INTO tasks (id, title, status, tenant, created_at) "
                         "VALUES ('t_other', 'Чужая', 'todo', 'room:other', 3)")
        self.con.commit()
        self.room = {"id": ROOM_ID, "board": "team", "tenant": "room:cafe", "title": "Кофейня"}
        self.records = [{"root_id": "t_root"}]

    def tearDown(self):
        self.con.close()

    def _mark(self):
        return read_cache.fingerprint(self.cfg, self.room, self.records, "team")

    def test_fingerprint_changes_when_child_card_of_room_changes(self):
        before = self._mark()
        self.con.execute("UPDATE tasks SET status='done' WHERE id='t_child'")
        self.con.commit()
        self.assertNotEqual(before, self._mark(),
                            "смена статуса карточки комнаты (не корня) должна менять отпечаток")

    def test_fingerprint_ignores_other_room_cards(self):
        before = self._mark()
        self.con.execute("UPDATE tasks SET status='done' WHERE id='t_other'")
        self.con.commit()
        self.assertEqual(before, self._mark(),
                         "чужая комната не должна сбрасывать кэш этой")

    def test_fingerprint_changes_when_room_settings_change(self):
        before = self._mark()
        room2 = dict(self.room, critic_mode="every_round")
        self.assertNotEqual(before, read_cache.fingerprint(self.cfg, room2, self.records, "team"))

    def test_lookup_honours_custom_ttl(self):
        mark = self._mark()
        read_cache.store("today_waiting", ROOM_ID, mark, {"x": 1})
        self.assertEqual(read_cache.lookup("today_waiting", ROOM_ID, mark, ttl=0.05), {"x": 1})
        time.sleep(0.07)
        self.assertIsNone(read_cache.lookup("today_waiting", ROOM_ID, mark, ttl=0.05))
        # общий потолок больше своего — запись ещё жива
        self.assertEqual(read_cache.lookup("today_waiting", ROOM_ID, mark), {"x": 1})


class DetailCacheTest(unittest.TestCase):
    def setUp(self):
        read_cache.invalidate()
        self.tmp = tempfile.mkdtemp(prefix="w41-detail-")
        self.cfg = TempCfg(Path(self.tmp))
        self.con = make_board(self.cfg.kanban_db("team"))
        self.con.execute("INSERT INTO tasks (id, title, status, tenant, created_at) "
                         "VALUES ('t_root', 'Корень', 'working', 'room:cafe', 1)")
        self.con.commit()

        class FakeApp:
            def __init__(self, cfg):
                self.cfg = cfg
                self.board = "team"
                self.calls = []

            def call(self, name, attr, *attempts):
                self.calls.append((name, attr))
                if name == "engine_read" and attr == "request_detail":
                    return {"id": "t_root", "status": "working", "tree": [{"id": "t_root"}],
                            "nested": {"items": [1, 2]}}
                return {}

        self.app = FakeApp(self.cfg)
        self.room = {"id": ROOM_ID, "board": "team", "tenant": "room:cafe"}

    def tearDown(self):
        self.con.close()

    def test_second_call_is_served_from_cache_and_returns_copy(self):
        import server.app as app_mod
        first = app_mod.App._detail(self.app, self.room, "t_root", [], False, {})
        self.assertEqual(len([c for c in self.app.calls if c[1] == "request_detail"]), 1)
        first["nested"]["items"].append(99)
        second = app_mod.App._detail(self.app, self.room, "t_root", [], False, {})
        self.assertEqual(len([c for c in self.app.calls if c[1] == "request_detail"]), 1,
                         "повторный GET не должен пересобирать деталь")
        self.assertEqual(second["nested"]["items"], [1, 2],
                         "кэш не должен мутировать через выданную копию")
        # смена статуса карточки — новый отпечаток, деталь собирается заново
        self.con.execute("UPDATE tasks SET status='done' WHERE id='t_root'")
        self.con.commit()
        app_mod.App._detail(self.app, self.room, "t_root", [], False, {})
        self.assertEqual(len([c for c in self.app.calls if c[1] == "request_detail"]), 2)


class TaskPlanTest(unittest.TestCase):
    def setUp(self):
        task_plan._norm_key.cache_clear()

    def test_lead_replies_attached_by_id_and_fragment(self):
        thread = [
            {"id": "c1", "author_kind": "agent", "author": "Лид", "at": 50,
             "text": "```json\n{\"plan_items\": [{\"text\": \"Собрать меню\", \"kind\": \"step\"}]}\n```"},
            {"id": "c2", "author_kind": "agent", "author": "Лид", "at": 120,
             "text": "p1: согласен, начинаем с доставки"},
            {"id": "c3", "author_kind": "agent", "author": "Лид", "at": 130,
             "text": "по пункту Собрать меню: уточняю состав"},
            {"id": "c4", "author_kind": "agent", "author": "Лид", "at": 90,
             "text": "старый ответ до вопроса"},
            {"id": "c5", "author_kind": "agent", "author": "Лид", "at": 140,
             "text": "просто болтовня"},
        ]
        items = [{"id": "p1", "text": "Собрать меню", "kind": "step", "status": "proposed",
                  "thread": [{"kind": "agree", "at": 100, "id": "h1"}]}]
        replies = task_plan._lead_replies(None, {}, RID, items, thread)
        ids = [entry["comment_id"] for _item_id, entry in replies]
        self.assertEqual(ids, ["c2", "c3"])
        self.assertTrue(all(entry["kind"] == "reply" for _i, entry in replies))

    def test_lead_replies_skips_when_no_human_answers(self):
        thread = [{"id": "c1", "author_kind": "agent", "author": "Лид", "at": 10,
                   "text": "p1: да"}]
        items = [{"id": "p1", "text": "Собрать меню", "kind": "step", "status": "proposed",
                  "thread": []}]
        self.assertEqual(task_plan._lead_replies(None, {}, RID, items, thread), [])

    def test_norm_key_cached(self):
        first = task_plan._norm_key("Собрать  меню, Ёлка!")
        second = task_plan._norm_key("Собрать  меню, Ёлка!")
        self.assertEqual(first, second)
        self.assertEqual(first, "собрать меню елка")
        self.assertGreaterEqual(task_plan._norm_key.cache_info().hits, 1)


class TaskSpecPlanReuseTest(unittest.TestCase):
    def test_open_items_uses_plan_from_detail(self):
        plan = {"items": [{"id": "p1", "text": "Собрать меню", "status": "proposed"}]}
        with mock.patch.object(task_spec, "_plan_mod",
                               side_effect=AssertionError("план не должен пересобираться")):
            items = task_spec.open_items(None, {"id": ROOM_ID}, RID, detail={"plan": plan},
                                         thread=[], plan=plan)
        self.assertEqual([(x["id"], x["kind"]) for x in items], [("p1", "plan_item")])

    def test_open_items_falls_back_to_plan_build_without_plan(self):
        class PlanMod:
            @staticmethod
            def view(cfg, room, rid, thread, meta):
                return {"items": [{"id": "p9", "text": "Смета", "status": "proposed"}]}

        with mock.patch.object(task_spec, "_plan_mod", return_value=PlanMod):
            items = task_spec.open_items(None, {"id": ROOM_ID}, RID, detail={}, thread=[])
        self.assertEqual([x["id"] for x in items], ["p9"])

    def test_attach_passes_detail_plan_to_summary(self):
        captured = {}

        def fake_summary(cfg, room, rid, thread=None, meta=None, plan=None):
            captured["plan"] = plan
            return {"state": "none", "version": 0, "passed": 0, "total": 0, "open_items": []}

        plan = {"items": [{"id": "p1", "text": "Собрать меню", "status": "proposed"}]}
        detail = {"id": RID, "plan": plan, "thread": [], "metadata": {}}
        with mock.patch.object(task_spec, "summary", side_effect=fake_summary):
            task_spec.attach(None, {"id": ROOM_ID}, RID, detail)
        self.assertIs(captured.get("plan"), plan)
        self.assertIn("spec", detail)


class SpendBatchTest(unittest.TestCase):
    def setUp(self):
        usage_mod._CONNS = usage_mod.threading.local()
        spend_full._ROWS_CACHE.clear()
        self.tmp = tempfile.mkdtemp(prefix="w41-spend-")
        base = Path(self.tmp)
        self.cfg = TempCfg(base)
        self.board = self.cfg.kanban_db("team")
        con = make_board(self.board)
        con.execute("ALTER TABLE tasks ADD COLUMN idempotency_key TEXT")
        con.execute("INSERT INTO tasks (id, title, status, tenant, created_at, idempotency_key) "
                    "VALUES ('t_root', 'Собрать меню', 'done', 'room:cafe', 1, '')")
        con.execute("INSERT INTO tasks (id, title, status, tenant, created_at, idempotency_key) "
                    "VALUES ('t_svod', 'Обновление свода (авто)', 'done', 'room:cafe', 1, '')")
        self.state_db = base / "hermes" / "state.db"
        self.state_db.parent.mkdir(parents=True, exist_ok=True)
        sc = sqlite3.connect(str(self.state_db))
        sc.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, model TEXT, api_call_count INT, "
                   "input_tokens INT, cache_read_tokens INT, cache_write_tokens INT, "
                   "output_tokens INT, reasoning_tokens INT, estimated_cost_usd REAL, "
                   "cost_status TEXT)")
        rows = [("s1", "sonnet", 3, 100, 1000, 0, 50, 0, 1.5, "ok"),
                ("s2", "haiku", 2, 50, 500, 0, 10, 0, 0.2, "ok"),
                ("s3", "haiku", 1, 10, 100, 0, 5, 0, 0.05, "ok")]
        sc.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
        sc.commit()
        sc.close()
        events = [("t_root", "owner_admitted", '{"session_id": "s1", "db": "%s"}' % str(self.state_db).replace("\\", "/")),
                  ("t_svod", "owner_admitted", '{"session_id": "s2", "db": "%s"}' % str(self.state_db).replace("\\", "/")),
                  ("t_svod", "reclaimed", '{"session_id": "s3", "db": "%s"}' % str(self.state_db).replace("\\", "/"))]
        for n, (tid, kind, payload) in enumerate(events, start=1):
            con.execute("INSERT INTO task_events (id, task_id, kind, payload) VALUES (?,?,?,?)",
                        (n, tid, kind, payload))
        con.execute("INSERT INTO task_runs (id, task_id, status, outcome, started_at, ended_at, metadata) "
                    "VALUES (1, 't_root', 'done', 'completed', 1, 2, '{}')")
        con.execute("INSERT INTO task_runs (id, task_id, status, outcome, started_at, ended_at, metadata) "
                    "VALUES (2, 't_svod', 'done', 'completed', 1, 2, '{}')")
        con.commit()
        con.close()

    def test_session_usage_many_matches_single_and_opens_db_once(self):
        calls = []
        real_connect = sqlite3.connect

        def counting_connect(*args, **kwargs):
            calls.append(args[0] if args else "")
            return real_connect(*args, **kwargs)

        ids = ["s1", "s2", "s3", "s_missing"]
        with mock.patch.object(usage_mod.sqlite3, "connect", side_effect=counting_connect):
            many = usage_mod.session_usage_many(str(self.state_db), ids)
        self.assertEqual(len(calls), 1, "state.db должен открываться один раз на пачку сессий")
        self.assertEqual(sorted(many), ["s1", "s2", "s3"])
        for sid in ("s1", "s2", "s3"):
            self.assertEqual(many[sid], usage_mod.session_usage(str(self.state_db), sid))

    def test_sessions_spend_uses_batch_not_per_session(self):
        events, meta = spend_full._session_rows(self.cfg, self.board, task_ids=None, since=0)
        seen = {}

        def fake_many(db, sids):
            seen["db"] = db
            seen["sids"] = list(sids)
            return {}

        with mock.patch.object(spend_full.usage_mod, "session_usage_many", side_effect=fake_many), \
                mock.patch.object(spend_full.usage_mod, "session_usage",
                                  side_effect=AssertionError("N+1 запрещён")):
            spend_full._sessions_spend(events, meta)
        self.assertEqual(len(seen.get("sids") or []), 3)
        self.assertEqual(Path(str(seen.get("db") or "")), self.state_db)

    def test_levels_cached_by_board_and_state_db_mark(self):
        room = {"id": ROOM_ID, "board": "team", "tenant": "room:cafe"}
        spend_full._ROWS_CACHE.clear()
        calls = {"n": 0}
        real = spend_full._sessions_spend

        def counting(events, meta):
            calls["n"] += 1
            return real(events, meta)

        with mock.patch.object(spend_full, "_sessions_spend", side_effect=counting):
            first = spend_full.levels(self.cfg, "team", room=room)
            second = spend_full.levels(self.cfg, "team", room=room)
        self.assertEqual(calls["n"], 1, "второй вызов должен брать строки из кэша")
        self.assertEqual(first["board"]["total"]["tokens"], second["board"]["total"]["tokens"])
        # s1: 100+1000+50=1150, s2: 50+500+10=560, s3: 10+100+5=115 → 1825
        self.assertEqual(first["room"]["total"]["tokens"], 1825)
        # сессия изменилась (state.db переписан) — отпечаток другой, пересчёт
        # (пауза: на Windows mtime обновляется тиками ~15,6 мс, иначе UPDATE
        # в том же тике не меняет отпечаток и тест ложно падает)
        time.sleep(0.05)
        sc = sqlite3.connect(str(self.state_db))
        sc.execute("UPDATE sessions SET output_tokens=500 WHERE id='s1'")
        sc.commit()
        sc.close()
        with mock.patch.object(spend_full, "_sessions_spend", side_effect=counting):
            third = spend_full.levels(self.cfg, "team", room=room)
        self.assertEqual(calls["n"], 2)
        self.assertGreater(third["board"]["total"]["tokens"],
                           first["board"]["total"]["tokens"])


class PlainLanguageCacheTest(unittest.TestCase):
    def setUp(self):
        plain._DIR_STATS_CACHE.clear()

    def test_dir_stats_cached_and_invalidated_by_dir_mtime(self):
        tmp = Path(tempfile.mkdtemp(prefix="w41-plain-"))
        for name in ("a.txt", "b.txt"):
            (tmp / name).write_text("x", encoding="utf-8")
        real_walk = plain.os.walk
        calls = {"n": 0}

        def counting_walk(*args, **kwargs):
            calls["n"] += 1
            return real_walk(*args, **kwargs)

        with mock.patch.object(plain.os, "walk", side_effect=counting_walk):
            first = plain._dir_stats(tmp)
            second = plain._dir_stats(tmp)
        self.assertEqual(first["files"], 2)
        self.assertEqual(second["files"], 2)
        self.assertEqual(calls["n"], 1, "повторный вызов должен брать счётчики из кэша")
        time.sleep(0.02)
        (tmp / "c.txt").write_text("y", encoding="utf-8")
        third = plain._dir_stats(tmp)
        self.assertEqual(third["files"], 3)

    def test_dir_stats_cap_reports_truncated(self):
        tmp = Path(tempfile.mkdtemp(prefix="w41-plaincap-"))
        for i in range(6):
            (tmp / ("f%d.txt" % i)).write_text("x", encoding="utf-8")
        old_limit = plain._DIR_STATS_LIMIT
        plain._DIR_STATS_LIMIT = 2
        try:
            stats = plain._dir_stats(tmp)
        finally:
            plain._DIR_STATS_LIMIT = old_limit
        self.assertTrue(stats.get("capped"))
        self.assertEqual(stats["files"], 2)


class FakeLog:
    def warning(self, *args, **kwargs):
        pass

    def error(self, *args, **kwargs):
        pass

    def info(self, *args, **kwargs):
        pass


class TodayCacheTest(unittest.TestCase):
    def setUp(self):
        read_cache.invalidate()
        self.tmp = tempfile.mkdtemp(prefix="w41-today-")
        self.cfg = TempCfg(Path(self.tmp))
        self.con = make_board(self.cfg.kanban_db("team"))
        self.con.execute("INSERT INTO tasks (id, title, status, tenant, created_at) "
                         "VALUES ('t_root', 'Корень', 'working', 'room:cafe', 1)")
        self.con.commit()
        self.room = {"id": ROOM_ID, "board": "team", "tenant": "room:cafe", "title": "Кофейня"}
        self.rec = {"root_id": "t_root", "title": "Корень", "created_at": 1}

    def tearDown(self):
        self.con.close()

    def _app(self):
        test = self

        class FakeApp:
            def __init__(self):
                self.cfg = test.cfg
                self.board = "team"
                self.log = FakeLog()
                self.detail_calls = 0

            def _rooms(self, include_archived=False):
                return [test.room]

            def _records(self, room_id, quiet=False):
                return [test.rec]

            def call(self, name, attr, *attempts):
                if name == "engine_read" and attr == "waiting_candidates":
                    return {"t_root"}
                if name == "engine_read" and attr == "today_states":
                    return {"t_root": {"status": "working"}}
                return {}

            def _detail(self, room, rid, extra=None, critic=None, answers=None, **kw):
                self.detail_calls += 1
                return {"id": rid, "status": "working", "open_questions": [
                    {"id": "q1", "text": "Вопрос", "answer_state": "open"}], "decisions": []}

            def _thread(self, room, rid):
                return []

            def _answers_view(self, room, rec, detail):
                pass

            def _limits_view(self, room, rec, detail):
                pass

            def _approvals_view(self, room, rec, detail):
                detail["needs_you"] = True
                for item in detail.get("open_questions") or []:
                    item["needs_you"] = True

        return FakeApp()

    def test_waiting_cached_by_fingerprint(self):
        app = self._app()
        sources = routes_today.LiveSources(app)
        real_items = routes_today.waiting_items
        calls = {"n": 0}

        def counting_items(a, room, rec):
            calls["n"] += 1
            return real_items(a, room, rec)

        with mock.patch.object(routes_today, "waiting_items", side_effect=counting_items):
            first = sources.waiting(self.room)
            second = routes_today.LiveSources(app).waiting(self.room)
        self.assertEqual(calls["n"], 1, "второй расчёт берётся из кэша по отпечатку")
        self.assertEqual([x["id"] for x in first["t_root"]], ["q1"])
        self.assertEqual(first, second)
        # новый файл состояния комнаты — отпечаток другой: сразу отдаётся прошлый
        # ответ (stale-while-revalidate), пересчёт идёт в фоне
        (self.cfg.state_dir / ROOM_ID / "answers.json").write_text("{}", encoding="utf-8")
        with mock.patch.object(routes_today, "waiting_items", side_effect=counting_items):
            third = routes_today.LiveSources(app).waiting(self.room)
            self.assertEqual(third, first, "прошлый ответ отдаётся мгновенно")
            self.assertTrue(read_cache.wait_idle(5.0), "фоновый пересчёт не завершился")
            fourth = routes_today.LiveSources(app).waiting(self.room)
        self.assertEqual(calls["n"], 2)
        self.assertEqual([x["id"] for x in third["t_root"]], ["q1"])
        self.assertEqual([x["id"] for x in fourth["t_root"]], ["q1"])

    def test_today_payload_cache_uses_fingerprint_not_only_ttl(self):
        app = self._app()
        builds = {"n": 0}
        fake_today = SimpleNamespace(
            CACHE_TTL_S=10.0,
            last_visit=lambda cfg: 100,
            build=lambda sources, last_visit_at=None, now=None: builds.__setitem__("n", builds["n"] + 1) or {"needs": [], "builds": builds["n"]},
        )
        app.mod = lambda name: fake_today
        app._has_mod = lambda name: True
        app.engine = lambda: contextlib.nullcontext()
        cache_store = {}
        app._today_cache = lambda: cache_store
        app._today_mark = lambda rooms: routes_today.TodayRoutes._today_mark(app, rooms)
        fake = app
        code, payload, _hdr = routes_today.TodayRoutes.h_today(fake, {}, {})
        self.assertEqual(code, 200)
        self.assertEqual(builds["n"], 1)
        # второй запрос при неизменных данных — из кэша
        code2, payload2, _hdr2 = routes_today.TodayRoutes.h_today(fake, {}, {})
        self.assertEqual(builds["n"], 1)
        self.assertEqual(payload2["builds"], 1)
        # файл состояния комнаты изменился — ключ отпечатка другой: прошлый ответ
        # отдаётся мгновенно, пересчёт идёт в фоне (stale-while-revalidate)
        (self.cfg.state_dir / ROOM_ID / "answers.json").write_text("{}", encoding="utf-8")
        code3, payload3, _hdr3 = routes_today.TodayRoutes.h_today(fake, {}, {})
        self.assertEqual(payload3["builds"], 1, "устаревший ответ отдан сразу, без новой сборки")
        self.assertTrue(read_cache.wait_idle(5.0), "фоновый пересчёт не завершился")
        code4, payload4, _hdr4 = routes_today.TodayRoutes.h_today(fake, {}, {})
        self.assertEqual(builds["n"], 2)
        self.assertEqual(payload4["builds"], 2)


class UsageViewNameErrorTest(unittest.TestCase):
    def test_usage_view_uses_detail_id_and_enriches(self):
        seen = {}

        class FakeThreadUsage:
            @staticmethod
            def usage_ids(detail):
                return ["t_root"]

            @staticmethod
            def attach(cfg, room, detail, ids=None):
                detail["usage"] = {"total": {"input_tokens": 10, "output_tokens": 5,
                                             "cache_read_tokens": 0, "cache_write_tokens": 0,
                                             "cost_usd": 0.1, "calls": 1},
                                   "by_model": []}

        def fake_enrich(cfg, room, rid, payload, detail=None, rec=None, card_ids=None):
            seen["rid"] = rid
            payload["split3"] = {"work": {"tokens": 15, "cost_usd": 0.1}}
            payload["split3_total"] = {"tokens": 15, "cost_usd": 0.1}
            payload["levels"] = {}
            payload["top_types"] = []
            payload["total_line"] = "Всего: 15 токенов, $0.10"
            return payload

        class FakeSelf:
            cfg = None
            log = FakeLog()

            def _has_mod(self, name):
                return True

            def mod(self, name):
                return FakeThreadUsage

        detail = {"id": RID, "tree": []}
        rec = {"root_id": RID}
        with mock.patch.object(spend_full, "enrich_usage", side_effect=fake_enrich):
            routes_read.ReadRoutes._usage_view(FakeSelf(), {"id": ROOM_ID}, rec, detail)
        self.assertEqual(seen.get("rid"), RID)
        self.assertIn("split3", detail.get("usage") or {})
        self.assertEqual(detail["usage"]["total_line"], "Всего: 15 токенов, $0.10")


class DeployTodaySpeedTest(unittest.TestCase):
    def _mono(self, values):
        seq = iter(values)
        return mock.patch.object(dl.time, "monotonic", side_effect=lambda: next(seq))

    def test_fast_warm_ok(self):
        sleeps = []
        # холодный 5.0 → прогрев 2-й 0.2 (в пороге), два замера 0.2/0.2
        with self._mono([0.0, 5.0, 5.1, 5.3, 5.4, 5.6, 5.7, 5.9]):
            res = dl.probe_today_speed(9000, limit_s=2.5, get=lambda path, t: (200, {}),
                                       sleep=sleeps.append)
        self.assertTrue(res["ok"])
        self.assertEqual(res["attempts"], [0.2, 0.2])
        self.assertEqual(res["warmup"], [5.0, 0.2])
        self.assertEqual(res["seconds"], 0.2)
        self.assertEqual(sleeps, [])

    def test_cold_warms_up_to_three_requests_then_measures(self):
        calls = {"n": 0}

        def get(path, t):
            calls["n"] += 1
            return 200, {}

        sleeps = []
        # 3 медленных прогрева (3.0, 3.1, 3.1), затем два быстрых замера
        with self._mono([0.0, 3.0, 3.0, 6.1, 6.1, 9.2, 9.2, 9.4, 9.4, 9.6]):
            res = dl.probe_today_speed(9000, limit_s=2.5, get=get, sleep=sleeps.append)
        self.assertTrue(res["ok"], res)
        self.assertEqual(calls["n"], 5)
        self.assertEqual(len(res["warmup"]), 3)
        self.assertEqual(res["attempts"], [0.2, 0.2])
        self.assertEqual(sleeps, [])

    def test_noisy_first_measure_retried_then_ok(self):
        sleeps = []
        # прогрев: 5.0 (медленно), 0.2 (в пороге); замер 3.1 (шум) → повтор 0.2
        with self._mono([0.0, 5.0, 5.1, 5.3, 5.4, 8.5, 6.6, 6.8]):
            res = dl.probe_today_speed(9000, limit_s=2.5, get=lambda path, t: (200, {}),
                                       sleep=sleeps.append)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["attempts"], [3.1, 0.2])
        self.assertEqual(res["seconds"], 0.2)
        self.assertEqual(sleeps, [dl.TODAY_RETRY_PAUSE_S])

    def test_slow_twice_fails_with_explanation(self):
        sleeps = []
        # все прогревы медленные (3.0/3.1/3.1), оба замера ~3.1/3.2 — реальные 3 с не проходят
        with self._mono([0.0, 3.0, 3.0, 6.1, 6.1, 9.2, 9.2, 12.3, 12.3, 15.5]):
            res = dl.probe_today_speed(9000, limit_s=2.5, get=lambda path, t: (200, {}),
                                       sleep=sleeps.append)
        self.assertFalse(res["ok"])
        self.assertEqual(len(res["attempts"]), 2)
        self.assertEqual(len(res["warmup"]), 3)
        self.assertIn(">", res["error"])
        self.assertIn("измерения", res["error"])
        self.assertIn("прогрев", res["error"])
        self.assertEqual(len(sleeps), 1)

    def test_warmup_failure_fails_without_retry(self):
        sleeps = []
        with self._mono([0.0, 1.0]):
            res = dl.probe_today_speed(9000, limit_s=2.5, get=lambda path, t: (503, {}),
                                       sleep=sleeps.append)
        self.assertFalse(res["ok"])
        self.assertIn("прогрев", res["error"])
        self.assertEqual(res["attempts"], [])
        self.assertEqual(sleeps, [])

    def test_timeout_first_then_retry_ok(self):
        codes = iter([(200, {}), (0, {}), (200, {})])
        sleeps = []
        with self._mono([0.0, 0.1, 0.2, 3.0, 3.1, 3.2]):
            res = dl.probe_today_speed(9000, limit_s=2.5, get=lambda path, t: next(codes),
                                       sleep=sleeps.append)
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(res["attempts"]), 2)
        self.assertEqual(len(sleeps), 1)


if __name__ == "__main__":
    unittest.main()
