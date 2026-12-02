# -*- coding: utf-8 -*-
"""W34-F1 (Д83): доводчик — версии моделей, честный счётчик, preflight, «не удалось остановить».

Тесты намеренно красные на старом коде:
* `model_key` склеивал `gpt-4-0613`/`gpt-4-0314`, `claude-sonnet-5`/`5-5`, срезал даты;
* `incidents_count` не считал `parked` (288 настоящих случаев прятались за «21»);
* `_park` глушил ошибку `card_stop` и всё равно писал «остановлено»;
* `thread_usage` брал ожидание по первому профилю и не видел сессии `reclaimed`
  (в `task_runs.metadata` только pid) — 953 прогона на чужой модели были невидимы;
* preflight не сканировал `review`, где и застряла `t_cf08e0ca`.

Песочница `tests.helpers.Sandbox`; реальные профили/доска только чтение.
"""
import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.agent_models as models_mod          # noqa: E402
import server.model_guard as guard                # noqa: E402
import server.thread_usage as thread              # noqa: E402
from tests.test_model_guard_preflight import (    # noqa: E402
    CHEAP, EXPECTED, LEAD, ROOM, TENANT, WORKER, Base)


class VersionKeyTests(unittest.TestCase):
    """`model_key` склеивает только известные незначимые отличия (C-03)."""

    def test_real_versions_are_different(self):
        pairs = [("gpt-4-0613", "gpt-4-0314"),
                 ("gpt-4.1-2025", "gpt-4.1-2026"),
                 ("claude-sonnet-5", "claude-sonnet-5-5"),
                 ("deepseek-v4.1-flash:1017", "deepseek-v4.1-flash:cloud"),
                 ("model:20240101", "model:20240601"),
                 ("deepseek-v4-pro:081", "deepseek-v4-pro:0813"),
                 ("claude-sonnet-5-5", "claude-haiku-5-5")]
        for left, right in pairs:
            self.assertNotEqual(models_mod.model_key(left), models_mod.model_key(right), left)
            self.assertEqual(models_mod.model_key_diff(left, right), "wrong", left)

    def test_known_build_case_and_provider_are_same(self):
        forms = ["deepseek-v4.1-flash:1017", "deepseek-v4.1-flash",
                 "deepseek/deepseek-v4.1-flash-1017", "DeepSeek-V4.1-Flash",
                 "ollama-cloud/deepseek-v4.1-flash:1017"]
        self.assertEqual({models_mod.model_key(f) for f in forms},
                         {"deepseek-v4.1-flash"})
        for form in forms[1:]:
            self.assertEqual(models_mod.model_key_diff(forms[0], form), "label_only", form)
        self.assertEqual(models_mod.model_key("deepseek-v4-pro:0813"),
                         models_mod.model_key("deepseek-v4-pro"))


class HonestIncidentTests(Base):
    """288 `parked` — один настоящий случай, а не «своя работа сторожа» (C-01)."""

    def test_parked_counts_once_with_attempts(self):
        now = int(time.time())
        for index in range(288):
            guard.incident(self.cfg, ROOM, "parked", card_id="t_cf08e0ca",
                           profile=WORKER, at=now - index)
        for index in range(10):
            guard.incident(self.cfg, ROOM, "fixed", card_id="t_fixed%02d" % index, at=now)
        for index in range(5):
            guard.incident(self.cfg, ROOM, "pinned", card_id="t_pin%02d" % index, at=now)
        self.assertEqual(guard.incidents_count(self.cfg, ROOM), 11)
        data = guard.incidents_breakdown(self.cfg, [self.room()], now=now)
        self.assertEqual(data["count"], 11)
        self.assertEqual(data["attempts"], 298)
        self.assertEqual(data["by_kind"].get("parked"), 288)
        self.assertEqual(data["service"], 5)       # только pinned
        card = [c for c in data["cards"] if c["card_id"] == "t_cf08e0ca"][0]
        self.assertEqual(card["attempts"], 288)
        self.assertIn("попыток: 298", data["text"])
        self.assertIn("удержано после чужой модели: 288", data["text"])


class ParkFailureTests(Base):
    """A2/C-01: упавший `card_stop` — «не удалось остановить», а не «остановлено»."""

    class FailEngine:
        def __init__(self, held=False, status="review"):
            self.calls = 0
            self.held = held
            self.status = status

        def card_stop(self, cfg, board, cid, **kw):
            self.calls += 1
            return {"ok": True, "held": self.held, "status": self.status,
                    "detail": "карточка снова в очереди"}

        def act(self, cfg, board, rid, action, **kw):
            return {}

    def park(self, cid, engine):
        card = {"id": cid, "assignee": WORKER, "status": "review",
                "provider": CHEAP[0], "model": CHEAP[1]}
        room = {"id": ROOM, "board": "team"}
        con = self.sa.connect()
        try:
            with mock.patch.object(guard, "_ew", lambda: engine):
                return guard._park(
                    self.cfg, room, card, room_id=ROOM, root_id=cid, profile=WORKER,
                    expected={"provider": EXPECTED[0], "model": EXPECTED[1]},
                    actual={"provider": CHEAP[0], "model": CHEAP[1]},
                    gmode="enforce", con=con)
        finally:
            con.close()

    def test_failed_stop_is_not_reported_as_stopped(self):
        cid = self.card(assignee=WORKER, status="review")
        engine = self.FailEngine(held=False, status="review")
        self.assertFalse(self.park(cid, engine))
        state = self.states()
        self.assertNotIn(cid, state.get("stopped") or {}, "записали «остановлено» при провале")
        failed = (state.get("stop_failed") or {}).get(cid) or {}
        self.assertEqual(failed.get("attempts"), 1, failed)
        self.assertEqual(failed.get("status"), "review", failed)
        kinds = [i.get("kind") for i in guard.incidents(self.cfg, ROOM)]
        self.assertIn("stop_failed", kinds)
        self.assertNotIn("parked", kinds)
        events = [e for e in guard.events(self.cfg, ROOM) if e.get("kind") == "stop_failed"]
        self.assertEqual(len(events), 1, events)
        self.assertIn("НЕ УДАЛОСЬ", events[0]["text"])
        summary = guard.stop_failed_summary(self.cfg, [self.room()])
        self.assertEqual(summary["count"], 1, summary)
        self.assertIn("НЕ УДАЛОСЬ" if False else "Не удалось остановить", summary["text"])
        diag = guard.diag_item(self.cfg, self.room())
        self.assertEqual(diag.get("stop_failed", {}).get("count"), 1, diag)
        self.assertEqual(diag.get("status"), "fail", diag)

        # повтор в пределах STOP_RETRY_S не дёргает движок и не копит журнал
        self.assertFalse(self.park(cid, engine))
        self.assertEqual(engine.calls, 1, "повторный card_stop раньше паузы")
        self.assertEqual(len([e for e in guard.events(self.cfg, ROOM)
                              if e.get("kind") == "stop_failed"]), 1)

    def test_retry_then_success_clears_failure(self):
        cid = self.card(assignee=WORKER, status="review")
        engine = self.FailEngine(held=False, status="review")
        self.assertFalse(self.park(cid, engine))

        def age(data):
            data["stop_failed"][cid]["at"] = int(time.time()) - guard.STOP_RETRY_S - 5
            data["stop_failed"][cid]["logged_at"] = int(time.time())

        guard._mutate(self.cfg, ROOM, age)
        self.assertFalse(self.park(cid, engine))
        failed = (self.states().get("stop_failed") or {}).get(cid) or {}
        self.assertEqual(failed.get("attempts"), 2, failed)
        self.assertEqual(len([e for e in guard.events(self.cfg, ROOM)
                              if e.get("kind") == "stop_failed"]), 1,
                         "повторная неудача не должна спамить журнал")

        good = self.FailEngine(held=True, status="blocked")
        guard._mutate(self.cfg, ROOM, age)
        self.assertTrue(self.park(cid, good))
        state = self.states()
        self.assertEqual((state.get("stopped") or {}).get(cid, {}).get("by"), "guard")
        self.assertNotIn(cid, state.get("stop_failed") or {})
        kinds = [i.get("kind") for i in guard.incidents(self.cfg, ROOM)]
        self.assertIn("parked", kinds)


class ThreadUsageExpectedTests(Base):
    """Oжидание по (карточка, профиль), `model_override`/комната, а не первый run (C-02)."""

    def set_room_models(self, mapping: dict) -> None:
        room = self.room()
        agent_models = dict(room.get("agent_models") or {})
        for profile, spec in mapping.items():
            agent_models[profile] = dict(spec)
        self.app.call("rooms", "update_room",
                      ((self.cfg, ROOM, {"agent_models": agent_models}), {}))

    def add_run(self, cid, profile, sid, *, event_only=False, status="done", outcome=None):
        con = self.sa.connect()
        try:
            cur = con.execute(
                "INSERT INTO task_runs (task_id, profile, status, started_at, metadata, outcome) "
                "VALUES (?,?,?,?,?,?)",
                (cid, profile, status, int(time.time()),
                 json.dumps({} if event_only else {"worker_session_id": sid}), outcome))
            run_id = cur.lastrowid
            if event_only:
                con.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                            "VALUES (?,?,?,?,?)",
                            (cid, run_id, "owner_admitted",
                             json.dumps({"session_id": sid}), int(time.time())))
            con.commit()
            return run_id
        finally:
            con.close()

    def wrong(self, ids):
        data = thread.summarize(self.cfg, self.room(), ids, fresh=True)
        return data["wrong_model"]

    def test_expected_is_per_run_profile_not_first_session(self):
        self.set_room_models({WORKER: {"provider": EXPECTED[0], "model": EXPECTED[1]},
                              LEAD: {"provider": "anthropic", "model": "claude-sonnet-5-5"}})
        root = self.sa.card(title="Смены", assignee="", status="triage", tenant=TENANT)
        cid = self.card(assignee=WORKER, status="done", parent=root,
                        model=EXPECTED[1], provider=EXPECTED[0])
        # сначала раунд руководителя, потом исполнителя — у каждого СВОЯ модель
        self.add_run(cid, LEAD, "sess-lead")
        self.add_run(cid, WORKER, "sess-worker")
        self.session(LEAD, "sess-lead", "claude-sonnet-5-5", "anthropic", calls=1,
                     tokens_in=100, tokens_out=10, cost=0.01)
        self.session(WORKER, "sess-worker", EXPECTED[1], EXPECTED[0], calls=1,
                     tokens_in=100, tokens_out=10, cost=0.0)
        wrong = self.wrong([root, cid])
        self.assertEqual(wrong["count"], 0, wrong)
        self.assertEqual(wrong["wrong"], 0, wrong)

    def test_reclaimed_session_without_metadata_is_visible(self):
        self.select_room_model(model=EXPECTED[1], provider=EXPECTED[0])
        root = self.sa.card(title="Смены", assignee="", status="triage", tenant=TENANT)
        cid = self.card(assignee=WORKER, status="done", parent=root,
                        model=EXPECTED[1], provider=EXPECTED[0])
        # ровно случай t_cf08e0ca: у снятого прогона в metadata только pid
        self.add_run(cid, WORKER, "sess-killed", event_only=True, status="reclaimed",
                     outcome="reclaimed")
        self.session(WORKER, "sess-killed", CHEAP[1], CHEAP[0], calls=2,
                     tokens_in=1000, tokens_out=100, cost=0.17)
        wrong = self.wrong([root, cid])
        self.assertEqual(wrong["wrong"], 1, wrong)
        self.assertEqual(wrong["count"], 1, wrong)
        self.assertEqual(wrong["items"][0]["actual"]["model"], CHEAP[1])
        self.assertEqual(wrong["items"][0]["expected"]["model"], EXPECTED[1])
        self.assertGreaterEqual(wrong["tokens"], 1100, wrong)

    def test_normal_review_rounds_are_not_restart_waste(self):
        self.select_room_model(model=EXPECTED[1], provider=EXPECTED[0])
        root = self.sa.card(title="Смены", assignee="", status="triage", tenant=TENANT)
        cid = self.card(assignee=WORKER, status="done", parent=root,
                        model=EXPECTED[1], provider=EXPECTED[0])
        self.add_run(cid, WORKER, "sess-r1", status="done", outcome="review_requested")
        self.add_run(cid, WORKER, "sess-r2", status="done", outcome="completed")
        for sid in ("sess-r1", "sess-r2"):
            self.session(WORKER, sid, EXPECTED[1], EXPECTED[0], calls=1,
                         tokens_in=100, tokens_out=10, cost=0.01)
        wrong = self.wrong([root, cid])
        self.assertEqual(wrong["restarts"], 0, wrong)
        self.assertEqual(wrong["count"], 0, wrong)

    def test_reclaimed_correct_model_is_restart_waste(self):
        self.select_room_model(model=EXPECTED[1], provider=EXPECTED[0])
        root = self.sa.card(title="Смены", assignee="", status="triage", tenant=TENANT)
        cid = self.card(assignee=WORKER, status="done", parent=root,
                        model=EXPECTED[1], provider=EXPECTED[0])
        self.add_run(cid, WORKER, "sess-killed", status="reclaimed", outcome="reclaimed")
        self.session(WORKER, "sess-killed", EXPECTED[1], EXPECTED[0], calls=1,
                     tokens_in=500, tokens_out=50, cost=0.01)
        wrong = self.wrong([root, cid])
        self.assertEqual(wrong["restarts"], 1, wrong)
        self.assertEqual(wrong["wrong"], 0, wrong)
        self.assertEqual(wrong["items"][0]["verdict"], "restart_waste")


class PreflightReviewTests(Base):
    """`review` — не «готовая к запуску», а место, где застряла t_cf08e0ca (C-04)."""

    def set_lead_model(self):
        room = self.room()
        agent_models = dict(room.get("agent_models") or {})
        agent_models[LEAD] = {"provider": "anthropic", "model": "claude-sonnet-5-5"}
        self.app.call("rooms", "update_room",
                      ((self.cfg, ROOM, {"agent_models": agent_models}), {}))

    def test_stale_override_on_review_is_repinned(self):
        self.select_room_model(model=EXPECTED[1], provider=EXPECTED[0])
        self.set_lead_model()
        # карточка проверяющего осталась с моделью исполнителя — ровно живой случай
        cid = self.card(assignee=LEAD, status="review",
                        model=EXPECTED[1], provider=EXPECTED[0])
        res = self.preflight()
        self.assertIn(cid, res["pinned"], res)
        row = self.row(cid)
        self.assertEqual(row.get("model_override"), "claude-sonnet-5-5")
        self.assertEqual(row.get("provider_override"), "anthropic")

    def test_review_run_on_wrong_model_is_reclaimed(self):
        self.select_room_model(model=EXPECTED[1], provider=EXPECTED[0])
        self.set_lead_model()
        cid = self.card(assignee=LEAD, status="review")
        fast, _calls = self.fast_push()
        real_push = models_mod.push_model
        models_mod.push_model = fast
        try:
            self.add_open_run(cid, LEAD, "sess-wrong", EXPECTED[1], EXPECTED[0])
            res = self.preflight()
            self.assertIn(cid, res["reclaimed"], res)
            self.assertEqual((self.states().get("reclaimed") or {}).get(cid, {}).get("count"), 1)
        finally:
            models_mod.push_model = real_push

    def add_open_run(self, cid, profile, sid, model, provider):
        con = self.sa.connect()
        try:
            con.execute("INSERT INTO task_runs (task_id, profile, status, started_at, metadata) "
                        "VALUES (?,?,?,?,?)",
                        (cid, profile, "running", int(time.time()) - 5,
                         json.dumps({"worker_session_id": sid})))
            con.execute("UPDATE tasks SET current_run_id=(SELECT max(id) FROM task_runs "
                        "WHERE task_id=?) WHERE id=?", (cid, cid))
            con.commit()
        finally:
            con.close()
        self.session(profile, sid, model, provider, calls=1, tokens_in=100, cost=0.01)


class CreationWithoutModelTests(Base):
    """Создание без модели не молчит (C-04)."""

    def test_model_args_reports_missing_model(self):
        import server.engine_write as ew
        with mock.patch.object(guard, "override_for_card",
                               side_effect=RuntimeError("реестр комнаты нечитаем")):
            args, settings = ew._model_args(self.cfg, self.room(), WORKER)
        self.assertEqual(args, [])
        self.assertTrue(settings.get("model_missing"), settings)
        self.assertIn("реестр комнаты нечитаем", str(settings.get("error")))
        kinds = [e.get("kind") for e in guard.events(self.cfg, ROOM)]
        self.assertIn("model_missing", kinds)


if __name__ == "__main__":
    unittest.main(verbosity=2)
