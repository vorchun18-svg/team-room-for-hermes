# -*- coding: utf-8 -*-
"""Волна 32, пакет A2 — свод и руководитель (Д32, Д34, Д35, Д42-сервер, серия «Принять»).

Проверяем ровно то, что требует `docs/WAVE32-RULES.md`, раздел «A2»:

* Д32 — корень в `triage`/`blocked` без живой работы = «руководитель остановился»
  (поле API, действие `resume_leader`, «жду t_…» как объяснение ожидания);
* Д34 — корень комнаты создаётся сразу руководителю (без `triage`), ветка, созданная
  не человеком, помечается «ПРЕДЛОЖЕНИЕ»;
* Д35 — свод всегда предложение: слова «готово/закрыто/передать» статус не меняют;
* Д42 (сервер) — ответ человека даёт счётчик «ждёт руководителя»;
* серия «Принять» подряд в окне 60 с = одно обновление свода;
* «ждёт запуска» вместо «не отвечает N мин» для карточки, которую воркер не брал.

Данные вымышленные: химчистка «Норд», кофейня «Пар», грузоперевозки «Вьюн».
Реальные модели и доска не используются: движок — фейк.

Запуск из корня рабочей копии:
    python -m unittest tests.test_w32_a2 -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import engine_write as ew          # noqa: E402
from server import svod_live                   # noqa: E402
from server import watchdog                    # noqa: E402

NOW = 1_760_000_000
V_AT = NOW - 3600


class FakeCfg:
    """Каталог состояния для серии «Принять»; доска и профили не нужны."""

    def __init__(self, base: Path):
        self.data_dir = base
        self.board = "team"
        self.tmp_dir = base / "tmp"
        self.tmp_dir.mkdir(parents=True, exist_ok=True)


def make_room(**over) -> dict:
    room = {"id": "laundry-nord", "title": "Химчистка «Норд»", "board": "team",
            "tenant": "room:laundry-nord", "orchestrator": "lead-olga",
            "critic": "critic-vera", "members": [], "auto_svod": True,
            "auto_svod_min_events": 1}
    room.update(over)
    return room


def node(task_id, status, role="worker", title="Сбор прайса", assignee="worker-petr",
         parent=None, runs=None, comments=None, **over) -> dict:
    out = {"id": task_id, "role": role, "status": status, "title": title,
           "assignee": assignee, "parent_ids": [parent] if parent else [],
           "finished_at": None, "summary_md": "", "metadata": {}, "runs": runs or [],
           "comments": comments or []}
    out.update(over)
    return out


def make_detail(root_status="triage", root_extra=None, children=None, text_md="",
                questions=None) -> dict:
    root = node("t_5000aaaa", root_status, role="root", title="Абонемент на приём белья",
                assignee="lead-olga")
    root.update(root_extra or {})
    detail = {"id": "t_5000aaaa", "status": root_status,
              "synthesis": {"state": "ready", "version": 2, "at": V_AT,
                            "text_md": text_md or "Версия 2: прайс на абонемент собран.",
                            "history": [{"version": 1, "kind": "initial",
                                         "task_id": "t_5000aaaa", "at": V_AT - 3600},
                                        {"version": 2, "kind": "revision",
                                         "task_id": "t_4000dddd", "at": V_AT}]},
              "tree": [root] + list(children or []),
              "thread": [], "open_questions": list(questions or []),
              "decisions": [], "next_steps": [], "answers": {"items": []}}
    return detail


def make_rec(**over) -> dict:
    rec = {"root_id": "t_5000aaaa", "extra_cards": [], "answers": {},
           "svod_event_key": "", "svod_launched_at": 0}
    rec.update(over)
    return rec


class FakeEngine:
    """Подмена `engine_write`: запоминаем вызов «Продолжить», ничего не запускаем."""

    def __init__(self, fail: bool = False):
        self.calls = []
        self.fail = fail

    def resume_card(self, cfg, board, task_id, *, reason=""):
        self.calls.append({"cfg": cfg, "board": board, "task_id": task_id, "reason": reason})
        if self.fail:
            raise RuntimeError("движок недоступен")
        return {"ok": True, "status": "todo", "steps": ["unblock", "promote"]}


# ------------------------------------------------------------ Д32: остановка ---
class LeaderStoppedTest(unittest.TestCase):
    """Д32: корень в triage/blocked — это «нужно ваше решение», а не «команда работает»."""

    def test_triage_root_is_leader_stopped_not_busy(self):
        done_child = node("t_5001bbbb", "done", parent="t_5000aaaa",
                          finished_at=V_AT - 300, summary_md="Собрано")
        detail = make_detail("triage", children=[done_child])
        live = svod_live.compute(detail, make_room(), make_rec(), now=NOW)
        self.assertEqual(live["state"], "leader_stopped")
        self.assertIn("Руководитель остановился", live["text"])
        self.assertNotEqual(live["text"], svod_live.WAITING_CARDS_TEXT,
                            "прежняя строка «ещё в работе» больше не показывается")
        self.assertEqual(svod_live.busy_cards(detail, make_rec(), NOW), [],
                         "остановленный руководитель не держит свод как «работа»")
        self.assertEqual([a["id"] for a in live["actions"]], ["resume_leader"])
        self.assertTrue(live["leader"]["stopped"])
        self.assertEqual(live["leader"]["card_id"], "t_5000aaaa")

    def test_plan_does_not_create_card_while_leader_stopped(self):
        detail = make_detail("blocked")
        decision = svod_live.plan(detail, make_room(), make_rec(), now=NOW + 7200)
        self.assertEqual((decision["action"], decision["reason"]), ("none", "leader_stopped"))

    def test_blocked_root_with_live_child_is_work(self):
        live_child = node("t_5002cccc", "running", parent="t_5000aaaa",
                          runs=[{"started_at": NOW - 120, "ended_at": None}])
        detail = make_detail("blocked", children=[live_child])
        state = svod_live.leader_state(detail, now=NOW)
        self.assertFalse(state["stopped"], "ждёт живого исполнителя — это работа")
        busy = [c["id"] for c in svod_live.busy_cards(detail, None, NOW)]
        self.assertIn("t_5002cccc", busy)
        self.assertNotIn("leader_stopped", svod_live.compute(detail, make_room(), make_rec(),
                                                             now=NOW)["state"])

    def test_waiting_text_links_to_card(self):
        child = node("t_5001bbbb", "done", parent="t_5000aaaa",
                     finished_at=V_AT - 300, summary_md="Прайс собран")
        detail = make_detail("triage", children=[child],
                             root_extra={"comments": [
                                 {"text": "Жду t_5001bbbb, пока соберут прайс"}]})
        state = svod_live.leader_state(detail, now=NOW)
        self.assertTrue(state["stopped"])
        self.assertEqual(state["waiting_for"]["task_id"], "t_5001bbbb")
        self.assertTrue(state["waiting_for"]["found"], "карточка есть в дереве задачи")
        self.assertEqual([a["label"] for a in state["actions"]], ["Продолжить"])

    def test_resume_leader_goes_through_engine(self):
        detail = make_detail("triage")
        cfg = FakeCfg(Path(tempfile.mkdtemp(prefix="w32a2-resume-")))
        engine = FakeEngine()
        res = svod_live.resume_leader(cfg, make_room(), detail, engine=engine, now=NOW)
        self.assertTrue(res["ok"])
        self.assertEqual(res["text"], svod_live.LEADER_RESUMED_TEXT)
        self.assertEqual([c["task_id"] for c in engine.calls], ["t_5000aaaa"])
        self.assertEqual(engine.calls[0]["board"], "team")

    def test_resume_leader_refuses_when_not_stopped(self):
        detail = make_detail("done")
        engine = FakeEngine()
        res = svod_live.resume_leader(None, make_room(), detail, engine=engine, now=NOW)
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "not_stopped")
        self.assertEqual(engine.calls, [], "движок не дёргаем зря")

    def test_resume_failure_is_human_error(self):
        detail = make_detail("triage")
        cfg = FakeCfg(Path(tempfile.mkdtemp(prefix="w32a2-fail-")))
        with self.assertRaises(svod_live.SvodError) as ctx:
            svod_live.resume_leader(cfg, make_room(), detail, engine=FakeEngine(True), now=NOW)
        self.assertEqual(ctx.exception.code, "conflict")
        self.assertIn("вернуть руководителя", ctx.exception.message)


# --------------------------------------------------------- Д35: свод-предложение ---
class SvodProposalTest(unittest.TestCase):
    """Д35: слова в тексте свода статус задачи не меняют."""

    def test_proposal_flag_and_claims(self):
        text = "Готово. Закрыто. Можно передать кодеру."
        detail = make_detail("triage", text_md=text)
        live = svod_live.compute(detail, make_room(), make_rec(), now=NOW)
        self.assertTrue(live["proposal"])
        self.assertEqual(live["proposal_label"], svod_live.SVOD_PROPOSAL_LABEL)
        for word in ("готово", "закрыто", "передать кодеру"):
            self.assertIn(word, live["claims_done"])
        self.assertEqual(detail["status"], "triage", "статус задачи не изменился")
        self.assertEqual(detail["tree"][0]["status"], "triage")

    def test_words_done_is_only_a_list_of_words(self):
        self.assertEqual(svod_live.words_done("обычный текст без оценок"), [])
        self.assertEqual(svod_live.words_done(""), [])


# ------------------------------------------------------- Д42: счётчик ожидания ---
class AwaitingLeaderTest(unittest.TestCase):
    """Д42 (сервер): ответ человека — «ждёт руководителя», с честным счётчиком."""

    def test_answer_counter(self):
        question = {"id": "q_1", "text": "Какой срок абонемента?", "answered": True,
                    "answer": "Три месяца", "answered_at": NOW - 60}
        detail = make_detail("todo", questions=[question])
        live = svod_live.compute(detail, make_room(), make_rec(), now=NOW)
        self.assertEqual(live["awaiting_leader"]["count"], 1)
        self.assertEqual(live["awaiting_leader"]["label"], svod_live.AWAIT_LEADER_LABEL)
        self.assertIn("ждёт руководителя", live["awaiting_leader"]["text"])

    def test_no_answers_no_counter(self):
        live = svod_live.compute(make_detail("todo"), make_room(), make_rec(), now=NOW)
        self.assertEqual(live["awaiting_leader"]["count"], 0)
        self.assertNotIn("text", live["awaiting_leader"])


# ------------------------------------------------------ A2 §5: серия «Принять» ---
class AcceptSeriesTest(unittest.TestCase):
    """Серия «Принять» подряд (окно 60 с) — одно обновление свода."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="w32a2-series-")
        self.cfg = FakeCfg(Path(self._dir.name))
        self.room = make_room()

    def tearDown(self):
        self._dir.cleanup()

    def test_second_accept_is_same_series(self):
        first = svod_live.accept_series(self.cfg, self.room, "t_5000aaaa", now=NOW)
        second = svod_live.accept_series(self.cfg, self.room, "t_5000aaaa", now=NOW + 20)
        self.assertTrue(first["new"])
        self.assertFalse(second["new"], "второе нажатие в окне — та же серия")
        self.assertEqual(second["count"], 2)
        self.assertEqual(second["until"], NOW + svod_live.ACCEPT_SERIES_S)

    def test_after_window_it_is_a_new_series(self):
        svod_live.accept_series(self.cfg, self.room, "t_5000aaaa", now=NOW)
        later = svod_live.accept_series(self.cfg, self.room, "t_5000aaaa",
                                        now=NOW + svod_live.ACCEPT_SERIES_S + 1)
        self.assertTrue(later["new"])
        self.assertEqual(later["count"], 1)

    # P2: счётчик и ожидание — на задачу, а не на комнату
    def test_series_is_counted_per_task(self):
        svod_live.accept_series(self.cfg, self.room, "t_5000aaaa", now=NOW)
        svod_live.accept_series(self.cfg, self.room, "t_5000aaaa", now=NOW + 10)
        other = svod_live.accept_series(self.cfg, self.room, "t_6000bbbb", now=NOW + 20)
        self.assertTrue(other["new"], "серия чужой задачи не продолжает эту")
        self.assertEqual(other["count"], 1)
        again = svod_live.accept_series(self.cfg, self.room, "t_5000aaaa", now=NOW + 30)
        self.assertEqual(again["count"], 3, "счётчик задачи, а не комнаты")
        self.assertEqual(svod_live.accept_series_open(self.cfg, self.room, now=NOW + 31,
                                                      rid="t_6000bbbb")["count"], 1)
        self.assertEqual(svod_live.accept_series_open(self.cfg, self.room, now=NOW + 31,
                                                      rid="t_7000cccc"), {})

    def test_tick_waits_for_series_end(self):
        svod_live.accept_series(self.cfg, self.room, "t_5000aaaa", now=NOW)
        detail = make_detail("done")
        fake_plan = {"action": "create", "reason": "ready", "events": {}, "key": "k1"}
        with mock.patch.object(svod_live, "plan", lambda *a, **k: dict(fake_plan)):
            res = svod_live.tick(self.cfg, self.room, make_rec(), detail,
                                 now=NOW + 10, since=0)
        self.assertEqual(res["reason"], "accept_series")
        self.assertEqual(res["next_update_at"], NOW + svod_live.ACCEPT_SERIES_S)
        self.assertIn("серия", res["text"].lower())


# ------------------------------------------------- Д34: корень сразу руководителю ---
class RootToLeaderTest(unittest.TestCase):
    """Д34: корень комнаты — без `triage`; ветка не от человека — «ПРЕДЛОЖЕНИЕ»."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="w32a2-root-")
        self.cfg = FakeCfg(Path(self._dir.name))
        self.calls = []

    def tearDown(self):
        self._dir.cleanup()

    def _fake_run_json(self, cfg, board, args, *rest, **kwargs):
        self.calls.append(list(args))
        return {"id": "t_6000eeee"}, 5

    def test_create_request_assigns_leader_without_triage(self):
        room = make_room()
        with mock.patch.object(ew, "with_context_pack", lambda cfg, room, body: body), \
                mock.patch.object(ew, "_with_models_block", lambda cfg, room, body: body), \
                mock.patch.object(ew, "assert_profile", lambda cfg, name, **kw: name), \
                mock.patch.object(ew, "_dispatcher_warning", lambda cfg: None), \
                mock.patch.object(ew, "_run_json", self._fake_run_json):
            res = ew.create_request(self.cfg, room, "hd-20261201-0001",
                                    "Абонемент", "Собрать прайс на абонемент",
                                    leader_ready=True)
        self.assertEqual(res["root_id"], "t_6000eeee")
        args = self.calls[0]
        self.assertNotIn("--triage", args, "корень больше не идёт на разбор декомпозеру")
        self.assertTrue(any(a == "--assignee=lead-olga" for a in args),
                        "корень сразу у руководителя: %s" % (args,))

    def test_root_without_leader_still_goes_to_triage(self):
        room = make_room(orchestrator="")
        with mock.patch.object(ew, "with_context_pack", lambda cfg, room, body: body), \
                mock.patch.object(ew, "_with_models_block", lambda cfg, room, body: body), \
                mock.patch.object(ew, "_dispatcher_warning", lambda cfg: None), \
                mock.patch.object(ew, "_run_json", self._fake_run_json):
            ew.create_request(self.cfg, room, "hd-20261201-0002", "Абонемент", "Текст",
                              leader_ready=True)
        self.assertIn("--triage", self.calls[0], "без руководителя разбирать некому")

    def test_mark_proposal_is_idempotent(self):
        once = ew.mark_proposal("Пункт плана про прайс")
        twice = ew.mark_proposal(once)
        self.assertTrue(once.startswith(ew.PROPOSAL_MARK))
        self.assertEqual(once, twice, "одна метка на тело")

    def test_child_card_from_app_is_marked_proposal(self):
        bodies = []

        def write_body(cfg, body, slug):
            bodies.append(body)
            path = Path(cfg.tmp_dir) / ("body-%d.txt" % len(bodies))
            path.write_text(body, encoding="utf-8")
            return path

        with mock.patch.object(ew, "_write_body", write_body), \
                mock.patch.object(ew, "assert_profile", lambda cfg, name, **kw: name), \
                mock.patch.object(ew, "_model_args", lambda cfg, room, name: ([], {})), \
                mock.patch.object(ew, "_push_reasoning", lambda *a, **k: None), \
                mock.patch.object(ew, "_run_json", self._fake_run_json):
            ew.create_child_card(self.cfg, make_room(), "team", "t_6000eeee", "worker-petr",
                                 "Ветка «Скидки»", "Предлагаю скидку на подписку",
                                 "branch", proposal=True)
        self.assertTrue(bodies[0].startswith(ew.PROPOSAL_MARK),
                        "ветка не от человека — помечена предложением")


# ------------------------------------------------- §6: «ждёт запуска», не «не отвечает» ---
class WatchdogQueuedTest(unittest.TestCase):
    """Карточку воркер ещё не брал — это «ждёт запуска», а не «не отвечает N мин»."""

    conf = watchdog.normalize({"warn_min": 10, "stop_min": 20})

    def test_not_taken_card_waits_launch(self):
        verdict = watchdog.classify(status="running", last_at=0, started_at=0,
                                    now=NOW, conf=self.conf, taken=False)
        self.assertEqual(verdict["state"], "queued")
        self.assertEqual(verdict["text"], "ждёт запуска")
        self.assertEqual(verdict["action"], "none")

    def test_taken_card_still_reports_hung(self):
        verdict = watchdog.classify(status="running", last_at=NOW - 25 * 60, started_at=0,
                                    now=NOW, conf=self.conf, taken=True)
        self.assertEqual(verdict["state"], "hung")

    def test_text_for_queued(self):
        text = watchdog.text_for({"state": "queued", "label": "Пётр",
                                  "card_title": "Сбор прайса", "idle_min": 14})
        self.assertIn("ждёт запуска", text)
        self.assertNotIn("не отвечает", text)


if __name__ == "__main__":
    unittest.main()
