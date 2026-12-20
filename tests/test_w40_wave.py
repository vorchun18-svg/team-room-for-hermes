# -*- coding: utf-8 -*-
"""Волна 40 (1.18.0): автоматика вместо нейронки, пауза/пуск, описания, полный расход.

Всё детерминированно, на временных каталогах/песочнице; профили Hermes не меняются.
    python -m unittest tests.test_w40_wave -v
"""
from __future__ import annotations

import contextlib
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.agent_models as models            # noqa: E402
import server.autorun_policy as policy          # noqa: E402
import server.deploy_state as deploy_state      # noqa: E402
import server.final_check as final_mod          # noqa: E402
import server.loop_guard as loops               # noqa: E402
import server.model_guard as guard              # noqa: E402
import server.plain_language as plain           # noqa: E402
import server.root_control as rc                # noqa: E402
import server.spend_full as spend               # noqa: E402
import server.supervision as sup                # noqa: E402
import server.svod_live as svod                 # noqa: E402
import server.thread as thread_mod              # noqa: E402
import server.rooms as rooms_mod                # noqa: E402
from tests.helpers import Sandbox, SimAgents    # noqa: E402

ROOM = {"id": "cafe", "title": "Кофейня", "orchestrator": "lead", "board": "team",
        "tenant": "room:cafe", "decision_trust": 0,
        "routine_model": {"provider": "ollama-cloud", "model": "routine-small", "reasoning": ""}}


class _Cfg:
    def __init__(self, base: Path):
        self.state_dir = base / "state"
        self.data_dir = base / "data"
        self.hermes_home = base / "hermes"
        self.sandbox = True
        self.board = "team"

    def kanban_db(self, board="team"):
        return Path(self.data_dir) / "state" / "kanban.db"


# ---------------------------------------------------------------- A1 ---
class RoutineModelTests(unittest.TestCase):
    def test_routine_cards_get_room_routine_model(self):
        cfg = SimpleNamespace(state_dir=Path(tempfile.gettempdir()))
        for title, key in (("Обновление свода (авто)", "svod-t_1-abc"),
                           ("Уточнение от Анны", "tr-note-t_1-xyz"),
                           ("Итоговая сверка с ТЗ", "t_1|2|3")):
            card = {"id": "t_1", "title": title, "idempotency_key": key,
                "provider": "ollama-cloud", "model": "routine-small"}
            self.assertTrue(models.is_routine_card(card), title)
            exp = guard.expected_model(cfg, ROOM, "lead", card_id="t_1", card=card)
            self.assertEqual(exp["source"], "routine", title)
            self.assertEqual(exp["model"], "routine-small", title)
            want = guard._want_for(cfg, ROOM, "lead", "t_1", card=card)
            self.assertEqual(want["model"], "routine-small")
            self.assertFalse(guard.needs_update(card, want))

    def test_routine_without_room_model_is_kept(self):
        cfg = SimpleNamespace(state_dir=Path(tempfile.gettempdir()))
        room = dict(ROOM, routine_model={})
        card = {"id": "t_2", "title": "Обновление свода (авто)",
                "provider": "deepseek", "model": "deepseek-small"}
        exp = guard.expected_model(cfg, room, "lead", card_id="t_2", card=card)
        self.assertEqual(exp["source"], "routine_keep")
        want = guard._want_for(cfg, room, "lead", "t_2", card=card)
        self.assertTrue(want.get("keep"))
        self.assertFalse(guard.needs_update(card, want), "сторож не снимает routine-модель")

    def test_fn_seed_has_routine_model(self):
        cfg = SimpleNamespace(data_dir=Path(tempfile.mkdtemp()), vault_dir=None)
        seeded = rooms_mod._seed_fn(cfg)
        self.assertTrue(seeded["routine_model"]["model"], "в fn выбрана routine-модель")


# ---------------------------------------------------------------- A2 ---
class LoopGuardTests(unittest.TestCase):
    def _db(self, outcomes):
        path = Path(tempfile.mkdtemp()) / "kanban.db"
        con = sqlite3.connect(str(path))
        con.execute("CREATE TABLE task_runs (id INTEGER PRIMARY KEY, task_id TEXT, outcome TEXT, status TEXT, started_at INT)")
        now = int(time.time())
        for idx, outcome in enumerate(outcomes):
            con.execute("INSERT INTO task_runs (task_id, outcome, status, started_at) VALUES (?,?,?,?)",
                        ("t_loop", outcome, outcome, now - 100 + idx))
        con.commit()
        con.close()
        return path

    def test_three_returns_block(self):
        path = self._db(["reclaimed", "reclaimed", "reclaimed"])
        info = loops.should_block(path, "t_loop")
        self.assertTrue(info["block"])
        self.assertEqual(info["count"], 3)
        self.assertIn("петля", info["reason"])

    def test_two_returns_not_block(self):
        path = self._db(["completed", "reclaimed"])
        info = loops.should_block(path, "t_loop")
        self.assertFalse(info["block"], info)

    def test_rate_limited_is_pause_with_timer(self):
        path = self._db(["rate_limited"])
        info = loops.rate_limit_pause_until(path, "t_loop")
        self.assertTrue(info["paused"])
        self.assertGreater(info["minutes"], 0)


# ---------------------------------------------------------------- A3 ---
class FinalCheckTests(unittest.TestCase):
    def test_key_is_spec_version_and_items_hash(self):
        store = {"version": 2, "items": [{"id": "i1", "text": "Меню"}, {"id": "i2", "text": "Смета"}]}
        h = final_mod.items_hash(store)
        self.assertEqual(len(h), 12)
        changed = {"version": 2, "items": [{"id": "i1", "text": "Меню"}, {"id": "i2", "text": "Смета и сроки"}]}
        self.assertNotEqual(h, final_mod.items_hash(changed))

    def test_trigger_only_on_spec_change_or_button(self):
        store = {"version": 1, "items": [{"id": "i1", "text": "Меню"}]}
        saved = {"store": store}
        calls = []

        def fake_load(cfg, rid):
            return json.loads(json.dumps(saved["store"]))

        def fake_save(cfg, st):
            saved["store"] = st

        def fake_view(cfg, room, rid, thread=None):
            return saved["store"]

        orig = (final_mod.spec_mod.load, final_mod.spec_mod.save, final_mod.spec_mod.view)
        final_mod.spec_mod.load = fake_load
        final_mod.spec_mod.save = fake_save
        final_mod.spec_mod.view = fake_view

        def engine(cfg, room, rid, body, key):
            calls.append(key)
            return "t_fc1"

        cfg = SimpleNamespace(state_dir=Path(tempfile.mkdtemp()))
        try:
            first = final_mod.tick(cfg, ROOM, "t_1", engine=engine, now=100)
            self.assertEqual(first["reason"], "grace")
            same = final_mod.tick(cfg, ROOM, "t_1", engine=engine, now=110)
            self.assertEqual(same["reason"], "duplicate", "то же ТЗ — сверку не ставим")
            self.assertEqual(calls, [])
            self.assertIn("t_1|1|", same["key"])
            auto = saved["store"].get("final_check_auto") or {}
            saved["store"] = {"version": 2, "items": [{"id": "i1", "text": "Меню"},
                                                      {"id": "i2", "text": "Сроки"}],
                              "final_check_auto": dict(auto)}
            changed = final_mod.tick(cfg, ROOM, "t_1", engine=engine, now=200)
            self.assertTrue(changed["scheduled"], changed)
            self.assertEqual(len(calls), 1)
            forced = final_mod.tick(cfg, ROOM, "t_1", engine=engine, now=300, force=True)
            self.assertTrue(forced["scheduled"], "кнопка запускает сверку и без смены ТЗ")
            self.assertEqual(len(calls), 2)
        finally:
            (final_mod.spec_mod.load, final_mod.spec_mod.save, final_mod.spec_mod.view) = orig

    def test_spec_view_get_does_not_start_check(self):
        from server import routes_spec as routes_spec_mod
        orig_tick = final_mod.tick
        final_mod.tick = lambda *a, **k: self.fail("GET не должен запускать итоговую сверку")
        orig_attach = routes_spec_mod.spec_mod.attach
        routes_spec_mod.spec_mod.attach = lambda cfg, room, rid, detail, **k: detail.setdefault(
            "spec", {"state": "approved", "version": 1, "passed": 0, "total": 1})
        fake = SimpleNamespace(cfg=SimpleNamespace(), log=SimpleNamespace(warning=lambda *a: None))
        try:
            detail = {}
            routes_spec_mod.TaskSpecRoutes._spec_view(fake, ROOM, "t_1", {}, detail)
            self.assertIn("spec", detail)
        finally:
            final_mod.tick = orig_tick
            routes_spec_mod.spec_mod.attach = orig_attach


# ---------------------------------------------------------------- A4 ---
class SvodEventsTests(unittest.TestCase):
    def _detail(self, version=1):
        return {"id": "t_1", "title": "Меню", "status": "running",
                "synthesis": {"version": version, "at": 100, "text_md": "Свод"},
                "tree": [{"id": "t_1", "status": "running", "role": "root",
                          "created_at": 50}], "thread": []}

    def test_service_notes_and_own_cards_are_not_events(self):
        detail = self._detail()
        detail["thread"] = [
            {"id": "c1", "at": 120, "author_kind": "mikhail", "text": "Обычное сообщение"},
            {"id": "c2", "at": 130, "author_kind": "agent", "text": "[Критик · итоговая сверка с ТЗ] всё ок"},
            {"id": "c3", "at": 140, "author_kind": "supervision", "text": "[Надзор · разобрать остановку] причина"},
        ]
        orig_digest = svod._digest
        svod._digest = lambda detail_, room, rec, thread, cutoff=None, cfg=None: {
            "version": 1, "count": 2, "answers": [], "decisions": [],
            "notes": [{"at": 120, "text": "Обычное сообщение"},
                      {"at": 130, "text": "[Критик · итоговая сверка с ТЗ] всё ок"},
                      {"at": 150, "text": "[Михаил · учтено] спасибо"}],
            "steps": [], "text": ""}
        try:
            ev = svod.events(detail, ROOM, {"extra_cards": [], "root_id": "t_1"})
            self.assertEqual(ev["behind"]["notes"], 1, ev)
            self.assertEqual(ev["total"], 1)
            self.assertTrue(svod._is_service_note("[Надзор] x"))
            self.assertFalse(svod._is_service_note("Обычное сообщение"))
        finally:
            svod._digest = orig_digest

    def test_zero_events_do_not_create(self):
        detail = self._detail()
        orig_digest = svod._digest
        svod._digest = lambda *a, **k: {"version": 1, "count": 0, "answers": [], "decisions": [],
                                        "notes": [], "steps": [], "text": ""}
        try:
            ev = svod.events(detail, ROOM, {"extra_cards": [], "root_id": "t_1"})
            self.assertEqual(ev["total"], 0)
            plan = svod.plan(detail, ROOM, {"extra_cards": [], "root_id": "t_1"}, now=1000)
            self.assertNotEqual(plan["action"], "create")
        finally:
            svod._digest = orig_digest


# ---------------------------------------------------------------- A5/B ---
class ThreadAndPauseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = _Cfg(self.tmp)
        self.room = dict(ROOM)
        self.calls = []
        self.notes = []
        self.orig = (thread_mod.card_row, thread_mod._comment, thread_mod._create_note,
                     thread_mod._lead, thread_mod.get_thread, thread_mod._last_comment_text,
                     thread_mod._sync_vault, thread_mod._open_note)
        thread_mod.card_row = lambda cfg, board, rid: {"status": "running", "assignee": "lead"}
        thread_mod._comment = lambda cfg, board, root, text: self.calls.append(text) or 1
        thread_mod._create_note = lambda cfg, room, board, root, row, text, attach, lead, urgent, **kw: (
            self.notes.append({"text": text, "urgent": urgent, **kw}) or "t_note1")
        thread_mod._lead = lambda room, row: "lead"
        thread_mod.get_thread = lambda *a, **k: []
        thread_mod._last_comment_text = lambda *a, **k: {"id": "c1", "text": "x"}
        thread_mod._sync_vault = lambda *a, **k: None
        thread_mod._open_note = lambda *a, **k: None

    def tearDown(self):
        (thread_mod.card_row, thread_mod._comment, thread_mod._create_note,
         thread_mod._lead, thread_mod.get_thread, thread_mod._last_comment_text,
         thread_mod._sync_vault, thread_mod._open_note) = self.orig

    def test_window_is_60_to_120_and_urgent_skips(self):
        self.assertEqual(thread_mod.clarify_window_s({}), 90)
        self.assertEqual(thread_mod.clarify_window_s({"clarify_window_s": 10}), 60)
        self.assertEqual(thread_mod.clarify_window_s({"clarify_window_s": 500}), 120)
        res = thread_mod.post_message(self.cfg, self.room, "t_0000cafe", "Проверь сроки")
        self.assertTrue(res.get("pending"), res)
        self.assertEqual(self.notes, [], "окно накопления: карточка не создаётся сразу")
        self.assertGreaterEqual(res["due_at"] - int(time.time()), 80)
        res2 = thread_mod.post_message(self.cfg, self.room, "t_0000cafe", "И проверь смету", urgent=True)
        self.assertFalse(res2.get("pending"))
        self.assertEqual(len(self.notes), 1, "urgent — без задержки")

    def test_flush_pending_creates_one_card_after_window(self):
        thread_mod.post_message(self.cfg, self.room, "t_0000cafe", "Первое")
        thread_mod.post_message(self.cfg, self.room, "t_0000cafe", "Второе")
        self.assertEqual(self.notes, [])
        early = thread_mod.flush_pending(self.cfg, self.room, now=int(time.time()) + 5)
        self.assertEqual(early["created"], 0)
        late = thread_mod.flush_pending(self.cfg, self.room, now=int(time.time()) + 200)
        self.assertEqual(late["created"], 1)
        self.assertIn("Первое", self.notes[0]["text"])
        self.assertIn("Второе", self.notes[0]["text"])

    def test_simple_ack_creates_no_card(self):
        res = thread_mod.post_message(self.cfg, self.room, "t_0000cafe", "спасибо")
        self.assertTrue(res.get("ack"), res)
        self.assertEqual(self.notes, [])
        self.assertTrue(any("[Михаил · учтено]" in c for c in self.calls))

    def test_pause_blocks_new_cards_and_survives_reload(self):
        engine = SimpleNamespace(
            card_stop=lambda cfg, board, cid, reason="": {"ok": True, "status": "blocked"},
            card_resume=lambda cfg, board, cid, reason="": {"ok": True, "status": "ready"})
        detail = {"tree": [{"id": "t_1", "status": "running"},
                           {"id": "t_2", "status": "running"}]}
        res = rc.pause_root(self.cfg, self.room, "t_1", detail=detail, engine=engine, now=100)
        self.assertTrue(res["paused"])
        self.assertEqual(res["stopped"], ["t_2"])
        self.assertTrue(rc.is_paused(self.cfg, self.room, "t_1"))
        ok, why = policy.may_autorun(self.cfg, self.room, "t_1", "svod_update",
                                     detail={"id": "t_1", "status": "running"}, now=200)
        self.assertFalse(ok)
        self.assertEqual(why, "paused")
        # пауза переживает перезапуск (читаем из файла заново)
        self.assertTrue(rc.load_state(self.cfg, self.room)["roots"]["t_1"]["paused"])
        started = rc.resume_root(self.cfg, self.room, "t_1", detail=detail, engine=engine, now=300)
        self.assertFalse(started["paused"])
        self.assertIn("t_2", started["resumed"])
        self.assertFalse(rc.is_paused(self.cfg, self.room, "t_1"))

    def test_deploy_quiet_status_for_header(self):
        deploy_state.write(self.cfg, {"waiting": True, "state": "started",
                                      "quiet_minutes": 2, "quiet_seconds": 30,
                                      "last_check": int(time.time())})
        st = deploy_state.status(self.cfg)
        self.assertTrue(st["waiting"])
        self.assertIn("Обновление ждёт тишины:", st["text"])
        self.assertIn("мин", st["text"])
        self.assertEqual(st["minutes"], 2)


# ---------------------------------------------------------------- D/E ---
class PlainLanguageTests(unittest.TestCase):
    def test_jargon_and_readability(self):
        text = plain.humanize("Сделать merge PR и рекурсивное удаление worktree после CI")
        self.assertNotIn("merge", text.lower())
        self.assertNotIn("worktree", text.lower())
        self.assertNotIn("CI", text)
        self.assertIn("слить ветку", text)
        self.assertIn("рабочая копия кода", text)
        self.assertIn("автопроверка", text)
        self.assertIn("вместе со всем содержимым", text)
        issues = plain.readability_issues("Очень длинное предложение " * 10 + "конец.")
        self.assertTrue(any(i["kind"] == "long_sentence" for i in issues))
        self.assertTrue(any(i["kind"] == "raw_id"
                            for i in plain.readability_issues("пункт t_abc12345")))

    def test_descriptions_proportional_to_importance(self):
        item = {"id": "s1", "title": "Шаг", "text": "Слить ветку",
                "why": "чтобы изменения попали в основную ветку",
                "consequence": "если согласиться — ветка сольётся; если нет — работа останется в стороне"}
        routine = plain.describe_item("step", item, "routine", {})
        self.assertEqual(len(routine["lines"]), 1)
        self.assertLessEqual(len(routine["text"]), 140)
        self.assertFalse(routine["detail_mode"])
        medium = plain.describe_item("step", item, "medium", {})
        self.assertEqual(len(medium["lines"]), 3)
        self.assertTrue(all(len(row["text"]) <= 110 for row in medium["lines"]))
        self.assertFalse(medium["detail_mode"])
        important = plain.describe_item("step", item, "important", {"title": "Задача"})
        self.assertTrue(important["detail_mode"])
        self.assertEqual(len(important["lines"]), 3)
        self.assertIn("details", important)
        self.assertTrue(important["details"]["source"])

    def test_critical_block_and_saved_check(self):
        base = Path(tempfile.mkdtemp())
        victim = base / "old-menu.txt"
        victim.write_text("меню", encoding="utf-8")
        item = {"id": "a1", "text": "рекурсивное удаление файлов " + str(victim),
                "why": "меню устарело", "reversible": False}
        crit = plain.describe_critical(item, {}, cfg=None)
        self.assertFalse(crit["saved"]["ok"])
        self.assertEqual(crit["label"], "копии не нашёл")
        self.assertTrue(crit["consent_disabled"])
        self.assertIn("Будет удалено", crit["what"])
        self.assertIn("вместе со всем содержимым", plain.humanize(item["text"]))
        (base / "old-menu.txt.bak").write_text("копия", encoding="utf-8")
        item2 = dict(item, text="рекурсивное удаление файлов " + str(victim))
        crit2 = plain.describe_critical(item2, {})
        self.assertTrue(crit2["saved"]["ok"], crit2["saved"])
        self.assertIn("сохранено", crit2["saved"]["text"])
        self.assertFalse(crit2["consent_disabled"])

    def test_describe_detail_sets_lines_and_critical(self):
        detail = {"title": "Задача", "open_questions": [
            {"id": "q1", "text": "Удалить старую папку /tmp/old", "why": "больше не нужна",
             "importance": {"level": "critical", "label": "необратимое", "why": "удаление"}}]}
        count = plain.describe_detail(detail, None, None)
        self.assertEqual(count, 1)
        item = detail["open_questions"][0]
        self.assertTrue(item["detail_mode"])
        self.assertIn("critical_plain", item)
        self.assertTrue(item["consent_disabled"])


# ---------------------------------------------------------------- F ---
class SpendFullTests(unittest.TestCase):
    def _fixture(self):
        base = Path(tempfile.mkdtemp())
        cfg = _Cfg(base)
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        (base / "data" / "state").mkdir(parents=True, exist_ok=True)
        db = cfg.kanban_db("team")
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, tenant TEXT, idempotency_key TEXT, created_at INT)")
        con.execute("CREATE TABLE task_runs (id INTEGER PRIMARY KEY, task_id TEXT, outcome TEXT, status TEXT, started_at INT)")
        con.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, payload TEXT)")
        con.execute("CREATE TABLE task_links (parent_id TEXT, child_id TEXT)")
        now = int(time.time())
        tasks = [
            ("t_work1", "Собрать меню кофейни", "room:cafe", "", now),
            ("t_svod1", "Обновление свода (авто)", "room:cafe", "svod-t_work1-a", now),
            ("t_fc1", "Итоговая сверка с ТЗ", "room:cafe", "t_work1|1|abc", now),
            ("t_loop1", "Собрать смету", "room:cafe", "", now),
        ]
        con.executemany("INSERT INTO tasks VALUES (?,?,?,?,?)", tasks)
        runs = [
            (1, "t_work1", "completed", "done", now - 500),
            (2, "t_svod1", "completed", "done", now - 400),
            (3, "t_fc1", "completed", "done", now - 300),
            (4, "t_loop1", "reclaimed", "reclaimed", now - 200),
            (5, "t_loop1", "reclaimed", "reclaimed", now - 150),
            (6, "t_loop1", "completed", "done", now - 100),
        ]
        con.executemany("INSERT INTO task_runs VALUES (?,?,?,?,?)", runs)
        con.execute("INSERT INTO task_links VALUES ('t_work1','t_fc1')")
        state = base / "hermes" / "state.db"
        state.parent.mkdir(parents=True, exist_ok=True)
        sc = sqlite3.connect(str(state))
        sc.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, model TEXT, api_call_count INT, input_tokens INT, cache_read_tokens INT, cache_write_tokens INT, output_tokens INT, reasoning_tokens INT, estimated_cost_usd REAL, cost_status TEXT)")
        sessions = [
            ("s1", "sonnet", 10, 1000, 2000, 0, 500, 0, 2.0, "ok"),        # работа
            ("s2", "haiku", 5, 500, 500, 0, 200, 0, 0.2, "ok"),          # фон (свод)
            ("s3", "haiku", 5, 400, 400, 0, 100, 0, 0.1, "ok"),          # фон (сверка)
            ("s4", "haiku", 3, 200, 200, 0, 50, 0, 0.05, "ok"),          # потеря (reclaimed)
            ("s5", "sonnet", 6, 600, 600, 0, 200, 0, 0.8, "ok"),         # потеря (повтор)
            ("s6", "sonnet", 8, 800, 800, 0, 300, 0, 1.2, "ok"),         # работа (t_loop1 3-й запуск? это повтор!)
            ("s7", "haiku", 2, 100, 100, 0, 50, 0, 0.02, "ok"),
        ]
        sc.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?)", sessions)
        sc.commit()
        sc.close()
        events = [
            ("t_work1", "owner_admitted", {"session_id": "s1", "db": str(state), "started_at": now - 500}),
            ("t_svod1", "owner_admitted", {"session_id": "s2", "db": str(state), "started_at": now - 400}),
            ("t_fc1", "owner_admitted", {"session_id": "s3", "db": str(state), "started_at": now - 300}),
            ("t_loop1", "owner_admitted", {"session_id": "s4", "db": str(state), "started_at": now - 200}),
            ("t_loop1", "owner_admitted", {"session_id": "s5", "db": str(state), "started_at": now - 150}),
            ("t_loop1", "owner_admitted", {"session_id": "s6", "db": str(state), "started_at": now - 100}),
        ]
        for tid, kind, payload in events:
            con.execute("INSERT INTO task_events (task_id, kind, payload) VALUES (?,?,?)",
                        (tid, kind, json.dumps(payload)))
        con.commit()
        con.close()
        return cfg, base

    def test_work_background_losses_add_up_to_total_and_models(self):
        cfg, _base = self._fixture()
        view = spend.collect(cfg, "team")
        self.assertEqual(view["source"], "state.db")
        total = view["total"]["tokens"]
        self.assertGreater(total, 0)
        parts = view["split"]
        self.assertEqual(parts["work"]["tokens"] + parts["background"]["tokens"]
                         + parts["losses"]["tokens"], total)
        self.assertEqual(round(parts["work"]["cost_usd"] + parts["background"]["cost_usd"]
                               + parts["losses"]["cost_usd"], 6), total and round(view["total"]["cost_usd"], 6))
        by_model_tokens = sum(m["tokens"] for m in view["by_model"])
        self.assertEqual(by_model_tokens, total)
        self.assertFalse(view["mismatch"], view["mismatch_text"])
        self.assertGreater(view["split"]["losses"]["tokens"], 0)
        self.assertTrue(any(t["type"] == "svod" for t in view["by_type"]))
        share = spend.loss_share(cfg, "team", tenant="room:cafe")
        self.assertTrue(share["available"])
        self.assertGreater(share["percent"], 0)

    def test_enrich_usage_and_levels(self):
        cfg, _base = self._fixture()
        payload = {"tokens": {"input": 3000, "cache_read": 4600, "cache_write": 0, "output": 1400},
                   "cost_usd": 4.37, "calls": 39, "source": "state.db", "models": []}
        detail = {"title": "Собрать меню кофейни", "idempotency_key": ""}
        rec = {"root_id": "t_work1", "extra_cards": [{"id": "t_svod1"}, {"id": "t_fc1"}]}
        out = spend.enrich_usage(cfg, ROOM, "t_work1", payload, detail=detail, rec=rec)
        split = out["split3"]
        total = out["split3_total"]["tokens"]
        self.assertEqual(split["work"]["tokens"] + split["background"]["tokens"]
                         + split["losses"]["tokens"], total)
        self.assertIn("levels", out)
        self.assertIn("task", out["levels"])
        self.assertIn("board", out["levels"])
        self.assertTrue(out["top_types"])
        self.assertIn("Всего", out["total_line"])

    def test_supervision_raises_loss_flag_over_20_percent(self):
        cfg, _base = self._fixture()
        room = dict(ROOM)
        orig = (sup.spend_full if hasattr(sup, "spend_full") else None)
        import server.spend_full as spend_mod
        orig_share = spend_mod.loss_share
        orig_reg = sup._registry
        spend_mod.loss_share = lambda *a, **k: {
            "available": True, "share": 0.35, "percent": 35, "tokens": 1000,
            "loss_tokens": 350, "cost_usd": 2.0, "loss_cost_usd": 0.7,
            "top": [{"type": "work", "label": "Исполнение", "loss_tokens": 350,
                     "loss_cost_usd": 0.7}]}
        sup._registry = lambda: SimpleNamespace(list_requests=lambda *a, **k: [])
        try:
            stats = sup.tick(cfg, room, now=int(time.time()))
            state = sup.load_state(cfg, room)
            self.assertTrue(state["loss_check"]["flagged"])
            self.assertIn("Доля потерь 35", state["loss_check"]["analysis"])
            self.assertEqual(stats.get("loss_flagged"), 1)
        finally:
            spend_mod.loss_share = orig_share
            sup._registry = orig_reg


if __name__ == "__main__":
    unittest.main()
