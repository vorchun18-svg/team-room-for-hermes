# -*- coding: utf-8 -*-
"""A2 волны 34: потолок стоимости, предупреждение о росте, суточный аудит (Д83 д, е).

Ни живой доски, ни настоящих профилей, ни моделей: доска и ``state.db`` — обычные
sqlite в песочнице, остановка карточки — подставные функции (в бою это штатные
``engine_write.card_stop`` и ``model_guard.mark_stopped``). Время подменяется.

Запуск:
    python -m unittest tests.test_w34_cost -v
"""
from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import audit_spend, cost_guard  # noqa: E402

NOW = 1_800_000_000
ROOM = {"id": "cafe", "title": "Кофейня", "orchestrator": "lead", "board": "team"}


class FakeCfg:
    """Песочница: данные, состояние, доска и Hermes — во временном каталоге."""

    def __init__(self, base: Path):
        self.data_dir = base / "data"
        self.state_dir = self.data_dir / "state"
        self.hermes_home = base / "hermes"
        self.vault_dir = base / "vault" / "Projects" / "Rooms"
        self.vault_enabled = True
        self.board = "team"
        self.mock = False
        self.demo = False
        self.sandbox = False
        for path in (self.data_dir, self.state_dir, self.hermes_home, self.vault_dir):
            path.mkdir(parents=True, exist_ok=True)
        db = self.data_dir / "rooms.json"
        db.write_text(json.dumps({"rooms": [dict(ROOM, tenant="room:cafe")]}), encoding="utf-8")

    def kanban_db(self, board=""):
        return self.data_dir / "kanban" / ("%s.db" % (board or "team"))


def make_board(cfg, cards):
    """Минимальная доска: tasks, task_links, task_runs (как читает `agent_models`)."""
    path = cfg.kanban_db("team")
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, status TEXT, "
                "assignee TEXT, tenant TEXT, created_at INTEGER, started_at INTEGER, "
                "finished_at INTEGER, model_override TEXT, provider_override TEXT, "
                "reasoning_effort TEXT)")
    con.execute("CREATE TABLE task_links (parent_id TEXT, child_id TEXT)")
    con.execute("CREATE TABLE task_runs (id INTEGER PRIMARY KEY, task_id TEXT, profile TEXT, "
                "status TEXT, started_at INTEGER, ended_at INTEGER, metadata TEXT)")
    con.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, "
                "payload TEXT)")
    for card in cards:
        con.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (card["id"], card.get("title", ""), card["status"], card.get("assignee", ""),
                     card.get("tenant", "room:cafe"), card.get("created_at", NOW - 3600),
                     card.get("started_at", NOW - 3600), card.get("finished_at"), None, None, None))
        if card.get("parent"):
            con.execute("INSERT INTO task_links VALUES (?,?)", (card["parent"], card["id"]))
        for index, sid in enumerate(card.get("sessions") or []):
            con.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, "
                        "metadata) VALUES (?,?,?,?,?,?)",
                        (card["id"], card.get("assignee", ""), "done", NOW - 3600 + index,
                         NOW - 3500 + index, json.dumps({"session_id": sid})))
    con.commit()
    con.close()


def make_sessions(cfg, rows, profile="barista"):
    """Поддельный ``state.db``: ровно те колонки, что читает расход."""
    path = (cfg.hermes_home / "state.db" if profile in ("", "default")
            else cfg.hermes_home / "profiles" / profile / "state.db")
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, model TEXT, billing_provider TEXT, "
                "api_call_count INTEGER, input_tokens INTEGER, output_tokens INTEGER, "
                "cache_read_tokens INTEGER, cache_write_tokens INTEGER, "
                "estimated_cost_usd REAL, started_at INTEGER)")
    for row in rows:
        con.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (row["id"], row.get("model", "model-x"), row.get("provider", "prov-x"),
                     row.get("calls", 1), row.get("input", 100), row.get("output", 50),
                     0, 0, row.get("cost"), row.get("at", NOW - 600)))
    con.commit()
    con.close()


class FakeEngine:
    def __init__(self):
        self.stops = []
        self.notes = []

    def card_stop(self, cfg, board, cid, **kw):
        self.stops.append({"card_id": cid, "board": board, "kwargs": kw})
        # Настоящий `engine_write.card_stop` возвращает `held`/`status`: `ok` значит
        # «работу снял», а не «удержал». W34-F1 проверяет именно удержание.
        return {"ok": True, "held": True, "status": "blocked", "terminated": True}

    def act(self, cfg, board, rid, action, **kw):
        self.notes.append(str(kw.get("text") or ""))
        return {}


class FakeGuard:
    def __init__(self):
        self.stopped = []
        self.events = []
        self.resumed = []

    def mark_stopped(self, cfg, room_id, card_id, **kw):
        self.stopped.append(dict(kw, card_id=card_id, room=room_id))
        return kw

    def record(self, cfg, room_id, kind, **kw):
        self.events.append(dict(kw, kind=kind))
        return {}

    def card_resume(self, cfg, room, board, card_id, **kw):
        self.resumed.append({"card_id": card_id, "kwargs": kw})
        return {"ok": True}


class BaseCase(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory(prefix="w34a2-")
        self.base = Path(self.tmp.name)
        self.cfg = FakeCfg(self.base)

    def tearDown(self):
        self.tmp.cleanup()

    def settings(self, **kw):
        cost_guard.save_settings(self.cfg, "cafe", dict({"mode": "stop"}, **kw))


class SettingsTest(BaseCase):
    def test_default_is_off(self):
        data = cost_guard.load_settings(self.cfg, "cafe")
        self.assertEqual(data["mode"], "off")
        self.assertEqual(data["card_usd"], 0.0)
        self.assertEqual(cost_guard.limits_of(data)["on"], False)

    def test_normalize_and_save(self):
        saved = cost_guard.save_settings(self.cfg, "cafe",
                                         {"mode": "СТОП", "card_usd": -5, "task_usd": 2})
        self.assertEqual(saved["mode"], "stop")          # регистр не важен
        self.assertEqual(saved["card_usd"], 0.0)         # отрицательное — «не задано»
        self.assertEqual(saved["task_usd"], 2.0)
        again = cost_guard.load_settings(self.cfg, "cafe")
        self.assertEqual(again["mode"], "stop")
        self.assertEqual(again["task_usd"], 2.0)

    def test_bad_mode_is_off(self):
        self.assertEqual(cost_guard.normalize_settings({"mode": "kill", "card_usd": 1})["mode"],
                         "off")
        self.assertLessEqual(cost_guard.normalize_settings({"card_usd": 1e12})["card_usd"],
                             cost_guard.LIMIT_MAX_USD)


class SpendTest(BaseCase):
    def build(self):
        make_board(self.cfg, [
            {"id": "t_card_a", "title": "Сборка меню", "status": "running",
             "assignee": "barista", "sessions": ["s1", "s2"]},
            {"id": "t_card_b", "title": "Смета", "status": "done",
             "assignee": "barista", "sessions": ["s3"]},
            {"id": "t_card_c", "title": "Ещё не шла", "status": "todo",
             "assignee": "barista", "sessions": []},
        ])
        make_sessions(self.cfg, [
            {"id": "s1", "cost": 0.4, "calls": 2, "input": 1000, "output": 100, "at": NOW - 900},
            {"id": "s2", "cost": 1.6, "calls": 6, "input": 4000, "output": 400, "at": NOW - 300},
            {"id": "s3", "cost": 0.05, "calls": 1, "input": 100, "output": 10, "at": NOW - 800},
            {"id": "s_orphan", "cost": 0.3, "calls": 3, "input": 500, "output": 50,
             "at": NOW - 500},
        ])

    def test_cards_and_tasks(self):
        self.build()
        data = cost_guard.cards_spend(self.cfg, ROOM, now=NOW)
        self.assertEqual(data["source"], "state.db")
        self.assertEqual(data["checked"], 2)             # карточка без запусков не в счёте
        card = next(c for c in data["cards"] if c["card_id"] == "t_card_a")
        self.assertEqual(card["runs"], 2)
        self.assertAlmostEqual(card["cost_usd"], 2.0, places=4)
        self.assertEqual(card["calls"], 8)
        self.assertEqual(card["tokens"], 5500)
        self.assertAlmostEqual(data["total_usd"], 2.05, places=4)
        # карточка без запусков честно отсутствует, а не «стоит ноль»
        self.assertFalse([c for c in data["cards"] if c["card_id"] == "t_card_c"])

    def test_growth_by_average(self):
        self.build()
        data = cost_guard.cards_spend(self.cfg, ROOM, now=NOW)
        growth = cost_guard.growth_findings(data)
        self.assertEqual(len(growth), 1)
        self.assertAlmostEqual(growth[0]["last_usd"], 1.6, places=4)
        self.assertAlmostEqual(growth[0]["avg_usd"], 0.4, places=4)
        self.assertIn("быстрее нормы", growth[0]["text"])

    def test_no_growth_for_single_run(self):
        make_board(self.cfg, [{"id": "t_only", "title": "Одна", "status": "done",
                               "assignee": "barista", "sessions": ["s1"]}])
        make_sessions(self.cfg, [{"id": "s1", "cost": 5.0, "at": NOW - 100}])
        data = cost_guard.cards_spend(self.cfg, ROOM, now=NOW)
        self.assertEqual(cost_guard.growth_findings(data), [])


class LimitTickTest(BaseCase):
    def build(self):
        make_board(self.cfg, [
            {"id": "t_card_a", "title": "Сборка меню", "status": "running",
             "assignee": "barista", "sessions": ["s1", "s2"]},
            {"id": "t_card_b", "title": "Смета", "status": "done",
             "assignee": "barista", "sessions": ["s3"]},
        ])
        make_sessions(self.cfg, [
            {"id": "s1", "cost": 0.4, "calls": 2, "at": NOW - 900},
            {"id": "s2", "cost": 1.6, "calls": 6, "at": NOW - 300},
            {"id": "s3", "cost": 0.05, "calls": 1, "at": NOW - 800},
        ])
        self.engine = FakeEngine()
        self.guard = FakeGuard()

    def run_tick(self, **settings):
        self.settings(**settings)
        with mock.patch.object(cost_guard, "_engine_write", lambda: self.engine), \
                mock.patch.object(cost_guard, "_guard", lambda: self.guard):
            return cost_guard.tick(self.cfg, ROOM, now=NOW)

    def test_off_does_nothing(self):
        self.build()
        stats = self.run_tick(mode="off", card_usd=0.5)
        self.assertEqual(stats.get("skipped"), "off")
        self.assertEqual(self.engine.stops, [])
        self.assertEqual(self.guard.stopped, [])

    def test_warn_only_says(self):
        self.build()
        stats = self.run_tick(mode="warn", card_usd=0.5)
        self.assertEqual(stats["stopped"], [])
        self.assertTrue(stats["warned"])
        self.assertEqual(self.engine.stops, [])
        self.assertEqual(self.guard.stopped, [])

    def test_stop_card_asks_human(self):
        self.build()
        stats = self.run_tick(mode="stop", card_usd=0.5)
        self.assertEqual(len(stats["stopped"]), 1)
        self.assertEqual(stats["stopped"][0]["card_id"], "t_card_a")
        self.assertEqual([s["card_id"] for s in self.engine.stops], ["t_card_a"])
        self.assertIn("needs_input", self.engine.stops[0]["kwargs"].get("kind", ""))
        # метка остановки: чтобы «Продолжить» и возобновление сообщением работали
        self.assertEqual(self.guard.stopped[0]["card_id"], "t_card_a")
        self.assertEqual(self.guard.stopped[0]["by"], "user")
        self.assertIn("потолок стоимости", self.guard.stopped[0]["reason"])
        # вопрос человеку — с вариантами, которые разбирает общий механизм ответов
        self.assertTrue(self.engine.notes)
        note = self.engine.notes[0]
        self.assertTrue(note.startswith(cost_guard.LEAD_QUESTION_MARK))
        self.assertIn("Продолжить", note)
        self.assertIn("Остановить", note)
        self.assertIn("А)", note)
        self.assertIn("Б)", note)

    def test_completed_card_is_not_stopped(self):
        self.build()
        stats = self.run_tick(mode="stop", task_usd=0.5)   # потолок задачи: 2.05 > 0.5
        self.assertEqual([s["card_id"] for s in self.engine.stops], ["t_card_a"])
        self.assertNotIn("t_card_b", [s["card_id"] for s in self.engine.stops])
        self.assertEqual(len(stats["stopped"]), 1)

    def test_tick_all_writes_snapshot(self):
        self.build()
        self.settings(mode="warn", card_usd=0.5)
        with mock.patch.object(cost_guard, "_engine_write", lambda: self.engine), \
                mock.patch.object(cost_guard, "_guard", lambda: self.guard):
            stats = cost_guard.tick_all(self.cfg, rooms=[dict(ROOM)], now=NOW)
        self.assertEqual(stats["warned"], 1)
        snap = cost_guard.read_snapshot(self.cfg)
        self.assertEqual(snap["at"], NOW)
        health = cost_guard.health(self.cfg)
        self.assertEqual(health["over_limit"], 1)
        self.assertTrue(health["warnings"])
        item = cost_guard.diag_item(self.cfg)
        self.assertEqual(item["id"], "spend")
        self.assertEqual(item["status"], "fail")
        self.assertIn("сверх потолка", item["value"])

    def test_answer_continue_resumes_card(self):
        """Ответ «Продолжить» возвращает в работу именно карточку, остановленную лимитом."""
        self.build()
        self.run_tick(mode="stop", card_usd=0.5)          # карточка остановлена по лимиту
        self.assertIn("t_card_a", cost_guard.cost_stopped(self.cfg, "cafe"))
        with mock.patch.object(cost_guard, "_guard", lambda: self.guard):
            resumed = cost_guard.resume_if_asked(
                self.cfg, ROOM, "t_card_a", "Продолжить — вернуть карточку в работу")
        self.assertEqual(resumed, ["t_card_a"])
        self.assertEqual([r["card_id"] for r in self.guard.resumed], ["t_card_a"])
        self.assertEqual(cost_guard.cost_stopped(self.cfg, "cafe"), {})

    def test_answer_stop_keeps_card_paused(self):
        self.build()
        self.run_tick(mode="stop", card_usd=0.5)
        with mock.patch.object(cost_guard, "_guard", lambda: self.guard):
            resumed = cost_guard.resume_if_asked(
                self.cfg, ROOM, "t_card_a", "Остановить — оставить на паузе")
        self.assertEqual(resumed, [])
        self.assertEqual(self.guard.resumed, [])
        self.assertIn("t_card_a", cost_guard.cost_stopped(self.cfg, "cafe"))

    def test_resume_ignores_manual_stops(self):
        """Ручную остановку (не через лимит) ответ по потолку не трогает."""
        self.build()
        with mock.patch.object(cost_guard, "_guard", lambda: self.guard):
            self.assertEqual(cost_guard.resume_if_asked(self.cfg, ROOM, "t_card_a",
                                                        "продолжай"), [])
        self.assertEqual(self.guard.resumed, [])

    def test_same_card_is_not_stopped_twice(self):
        """Повторный проход не задаёт второй вопрос по той же карточке."""
        self.build()
        first = self.run_tick(mode="stop", card_usd=0.5)
        self.assertEqual(len(first["stopped"]), 1)
        second = self.run_tick(mode="stop", card_usd=0.5)
        self.assertEqual(second["stopped"], [])
        self.assertEqual(len(self.engine.stops), 1)
        self.assertEqual(len(self.engine.notes), 1)


class AuditTest(BaseCase):
    def build(self):
        make_board(self.cfg, [
            {"id": "t_card_a", "title": "Сборка меню", "status": "running",
             "assignee": "barista", "sessions": ["s1", "s2"]},
            {"id": "t_card_b", "title": "Смета", "status": "done",
             "assignee": "barista", "sessions": ["s3"]},
        ])
        make_sessions(self.cfg, [
            {"id": "s1", "cost": 0.4, "calls": 2, "at": NOW - 900},
            {"id": "s2", "cost": 1.6, "calls": 6, "at": NOW - 300},
            {"id": "s3", "cost": 0.05, "calls": 1, "at": NOW - 800},
            {"id": "s_orphan", "cost": 0.3, "calls": 3, "at": NOW - 500},
        ])
        # Реестр комнаты + события доски: так `limits.card_index` знает, чьи это сессии.
        room_state = self.cfg.state_dir / "cafe"
        room_state.mkdir(parents=True, exist_ok=True)
        (room_state / "requests.json").write_text(json.dumps({"requests": [
            {"root_id": "t_root", "title": "Меню",
             "extra_cards": [{"id": "t_card_a"}, {"id": "t_card_b"}]}]}), encoding="utf-8")
        con = sqlite3.connect(str(self.cfg.kanban_db("team")))
        for index, (task_id, sid) in enumerate(
                [("t_card_a", "s1"), ("t_card_a", "s2"), ("t_card_b", "s3")]):
            con.execute("INSERT INTO task_events (task_id, kind, payload) VALUES (?,?,?)",
                        (task_id, "owner_admitted", json.dumps({"session_id": sid})))
        con.commit()
        con.close()

    def test_run_writes_report_and_mirror(self):
        self.build()
        report = audit_spend.run(self.cfg, rooms=[dict(ROOM)], now=NOW, write=True)
        kinds = {f["kind"] for room in report["rooms"] for f in room["findings"]}
        self.assertIn("repeat", kinds)                      # у карточки два запуска
        self.assertIn("over_threshold", kinds)              # 2.0 > порога 1.0
        self.assertEqual(report["no_card"]["sessions"], 1)  # сессия вне карточки
        self.assertEqual(report["no_card"]["calls"], 3)
        self.assertTrue(report["files"].get("json"))
        self.assertTrue(report["files"].get("md"))
        mirror = self.cfg.vault_dir / "cafe" / "Аудит расхода.md"
        self.assertTrue(mirror.is_file())
        text = mirror.read_text(encoding="utf-8")
        self.assertIn("Аудит расхода", text)
        self.assertIn("Повторные запуски", text)
        # полный отчёт — в данных приложения
        json_path, md_path = audit_spend.report_paths(self.cfg, now=NOW)
        self.assertTrue(json_path.is_file())
        self.assertTrue(md_path.is_file())

    def test_latest_and_daily_once(self):
        self.build()
        first = audit_spend.maybe_run_daily(self.cfg, now=NOW)
        self.assertTrue(first.get("ok"))
        latest = audit_spend.latest(self.cfg)
        self.assertGreaterEqual(latest["totals"]["findings"], 2)
        second = audit_spend.maybe_run_daily(self.cfg, now=NOW + 3600)
        self.assertEqual(second.get("skipped"), "already_today")
        tomorrow = audit_spend.due(self.cfg, now=NOW + 86400)
        self.assertTrue(tomorrow)

    def test_mirror_off_when_vault_disabled(self):
        self.build()
        self.cfg.vault_enabled = False
        report = audit_spend.run(self.cfg, rooms=[dict(ROOM)], now=NOW, write=True)
        self.assertEqual(report["files"].get("mirrors"), [])
        self.assertFalse((self.cfg.vault_dir / "cafe" / "Аудит расхода.md").exists())

    def test_wrong_model_verdict_uses_normalization(self):
        room = dict(ROOM)
        fake_guard = mock.Mock()
        fake_guard.wrong_model_spend.return_value = {"cards": [
            {"card_id": "t_a", "profile": "barista", "calls": 3, "cost_usd": 0.2,
             "expected": {"provider": "prov", "model": "model-x:1017"},
             "provider": "prov", "model": "model-X"},
        ]}
        cost_guard_mod = cost_guard

        def fake_module(name):
            if name == "model_guard":
                return fake_guard
            if name == "cost_guard":
                return cost_guard_mod
            raise ImportError(name)

        with mock.patch.object(audit_spend, "_module", fake_module), \
                mock.patch.object(cost_guard, "model_key", lambda v: "model-x"):
            findings = audit_spend.wrong_model_findings(self.cfg, room)
        self.assertEqual(findings, [])       # разное написание — не потеря, не находка


class StopFailureTests(LimitTickTest):
    """W34-F1 / C-07: упавший card_stop — не «остановлено», без вопроса и без метки."""

    class FailEngine(FakeEngine):
        def card_stop(self, cfg, board, cid, **kw):
            self.stops.append({"card_id": cid, "board": board, "kwargs": kw})
            return {"ok": True, "held": False, "status": "review",
                    "detail": "карточка снова в очереди"}

    def test_failed_stop_is_not_reported_as_stopped(self):
        self.build()
        self.engine = self.FailEngine()
        stats = self.run_tick(mode="stop", card_usd=0.5)
        self.assertEqual(stats["stopped"], [], "провал записан как остановка")
        self.assertEqual(len(stats["stop_failed"]), 1, stats)
        self.assertEqual(stats["stop_failed"][0]["card_id"], "t_card_a")
        self.assertEqual(cost_guard.cost_stopped(self.cfg, "cafe"), {},
                         "карточка попала в реестр остановленных")
        self.assertEqual(self.guard.stopped, [], "поставили метку stopped при провале")
        self.assertEqual(self.engine.notes, [], "задали человеку вопрос при провале")
        failed = cost_guard.cost_failed(self.cfg, "cafe")
        self.assertEqual(failed["t_card_a"]["attempts"], 1, failed)
        self.assertEqual(failed["t_card_a"]["status"], "review", failed)
        failed["t_card_a"]["at"] = NOW + 10000
        cost_guard._save_cost_failed(self.cfg, "cafe", {"t_card_a": failed})

        # повтор раньше STOP_RETRY_S не дёргает движок (реестр отдаём напрямую:
        # файловый кэш состояния может отдать прошлую секунду)
        calls = len(self.engine.stops)
        with mock.patch.object(cost_guard, "cost_failed",
                               lambda cfg, rid: {"t_card_a": dict(failed["t_card_a"])}):
            self.run_tick(mode="stop", card_usd=0.5)
        self.assertEqual(len(self.engine.stops), calls, "повторный card_stop раньше паузы")

        # снимок сторожа и «Проверки системы» видят отдельное состояние
        with mock.patch.object(cost_guard, "_engine_write", lambda: self.engine), \
                mock.patch.object(cost_guard, "_guard", lambda: self.guard):
            cost_guard.tick_all(self.cfg, rooms=[dict(ROOM)], now=NOW)
        health = cost_guard.health(self.cfg)
        self.assertEqual(health.get("stop_failed_count"), 1, health)
        self.assertIn("НЕ удалось остановить", health.get("text") or "")
        self.assertIn("cost_stop_failed",
                      [w.get("code") for w in health.get("warnings") or []], health)
        diag = cost_guard.diag_item(self.cfg)
        self.assertEqual(diag.get("status"), "fail", diag)
        self.assertIn("Не удалось остановить", diag.get("hint") or "")

    def test_retry_success_marks_stopped_once(self):
        self.build()
        self.engine = self.FailEngine()
        self.run_tick(mode="stop", card_usd=0.5)
        failed = cost_guard.cost_failed(self.cfg, "cafe")["t_card_a"]
        failed["at"] = NOW - cost_guard.STOP_RETRY_S - 1
        cost_guard._save_cost_failed(self.cfg, "cafe", {"t_card_a": failed})
        self.engine = FakeEngine()          # теперь движок удерживает
        stats = self.run_tick(mode="stop", card_usd=0.5)
        self.assertEqual(len(stats["stopped"]), 1, stats)
        self.assertEqual(stats["stop_failed"], [])
        self.assertIn("t_card_a", cost_guard.cost_stopped(self.cfg, "cafe"))
        self.assertEqual(cost_guard.cost_failed(self.cfg, "cafe"), {})
        self.assertEqual(self.guard.stopped[0]["card_id"], "t_card_a")


if __name__ == "__main__":
    unittest.main(verbosity=2)
