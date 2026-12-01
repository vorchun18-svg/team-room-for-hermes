# -*- coding: utf-8 -*-
"""W32 A1 — «решения без эха» (дефекты 57, 33, 44, 50-сервер, 58-сервер).

Что проверяется:

* Д57: решение определяется ТЕМОЙ и номером вопроса, а не текстом; строка
  «… — принято» не бывает «предложенной»; три обновления свода подряд новых
  предложений не дают; запись «только номер + статус» новых решений не создаёт;
* Д33/Д44: ответ на вопрос с `q_id` закрывает связанное решение-эхо
  («принято вами — ответом на вопрос»), эхо не ждёт второго «Принять»;
* Д58-сервер: «От вас нужно» не показывает хвосты принятых/архивных задач,
  отдаёт их в `closed_leftovers`, дубли решений по теме склеивает;
* §5: `tools/cleanup_decision_echoes.py` — dry-run по умолчанию, `--apply` только
  с явным `--data-dir` и отказ на боевом каталоге.

Только песочница: временный `TEAMROOM_DATA`, нейтральные сферы (кофейня,
химчистка, грузоперевозки). Реальные модели и боевая доска не трогаются.

    python -m unittest tests.test_w32_echo -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for path in (str(ROOT), str(ROOT / "tools")):
    if path not in sys.path:
        sys.path.insert(0, path)

import server.answers as answers_mod            # noqa: E402
import server.config as config_mod              # noqa: E402
import server.ingest as ingest_mod              # noqa: E402
import server.normalize_meta as meta_mod        # noqa: E402
import server.read_view as view_mod             # noqa: E402
import server.rooms as rooms_mod                # noqa: E402
import cleanup_decision_echoes as cleanup       # noqa: E402

AT = 1793165000


def make_detail(root_id: str = "t_a1", at: int = AT, decisions=None, version: int = 1,
                source_task: str = "t_a1", questions=None) -> dict:
    return {
        "id": root_id,
        "title": "Химчистка: приём одежды и сроки",
        "text": "Разобрать приём одежды и сроки",
        "created_at": at - 4000,
        "finished_at": at,
        "mode": "auto",
        "critic": False,
        "synthesis": {"state": "ready", "text_md": "Готовый свод.", "author": "team-director",
                      "at": at, "version": version, "source_task": source_task},
        "next_steps": [{"id": "ns_1", "text": "Согласовать прайс приёмки", "owner": "mikhail",
                        "due": None, "state": "open"}],
        "open_questions": questions if questions is not None else [],
        "decisions": decisions if decisions is not None else [],
        "future_questions": [],
        "stage": {"current": None, "phases": []},
        "artifacts": [],
        "report": None,
        "warnings": [],
    }


class EchoNormalizeTest(unittest.TestCase):
    def test_status_word_never_proposed(self):
        rows = meta_mod._decisions([
            "Срок годности не указываем — принято",
            "Возврат за наш счёт (q_f57d9472) — принято",
            "Бренд не меняем — отклонено",
            "Старую вывеску снимаем — снято",
            "Набор 4 капсулы = 55 R$ (предложено)",
        ])
        self.assertEqual([row["status"] for row in rows],
                         ["accepted", "accepted", "rejected", "dismissed", "proposed"])

    def test_decoration_is_not_part_of_the_text(self):
        rows = meta_mod._decisions(["Срок годности не указываем — принято (владелец: Михаил)"])
        self.assertEqual(rows[0]["text"], "Срок годности не указываем")
        self.assertIsNone(rows[0]["q_id"])

    def test_qid_from_parentheses_and_same_theme_id(self):
        first = meta_mod._decisions(["Возврат за наш счёт (q_f57d9472) — принято"])[0]
        second = meta_mod._decisions(["Возврат за наш счёт (q_f57d9472)"])[0]
        self.assertEqual(first["q_id"], "q_f57d9472")
        self.assertEqual(second["q_id"], "q_f57d9472")
        self.assertEqual(first["id"], second["id"])       # id по номеру вопроса

    def test_same_topic_similarity(self):
        self.assertTrue(meta_mod.same_decision(
            "Набор 4 капсулы = 55 R$ (единица продажи)",
            "Набор 4 капсулы = 55 R$, единица продажи"))
        self.assertTrue(meta_mod.same_decision(
            "Единица продажи — набор 4 капсулы",
            "единица продажи: набор 4 капсулы"))
        self.assertFalse(meta_mod.same_decision(
            "Срок годности не указываем", "Стирка деликатных вещей"))


class IngestEchoTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tr-w32-echo-")
        self.tmp = Path(self._tmp.name)
        self._env = mock.patch.dict(os.environ, {
            "TEAMROOM_DATA": str(self.tmp / "data"),
            "TEAMROOM_VAULT_DIR": str(self.tmp / "vault"),
            "TEAMROOM_HERMES_HOME": str(self.tmp / "hermes"),
        })
        self._env.start()
        self.cfg = config_mod.load()
        self.cfg.ensure_dirs()
        rooms_mod.seed_defaults(self.cfg)
        self.cafe = rooms_mod.get_room(self.cfg, "cafe")

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def decisions(self) -> list[dict]:
        return ingest_mod.load_state(self.cfg, "cafe")["decisions"]

    def test_accept_then_three_svod_updates_add_no_new_proposals(self):
        base = {"text": "Возврат за наш счёт (q_f57d9472)", "why": "клиент платит за приёмку",
                "status": "proposed"}
        ingest_mod.ingest_request(self.cfg, self.cafe, make_detail(decisions=[base]))
        # «Принять» — решение принято в своде
        ingest_mod.ingest_request(self.cfg, self.cafe, make_detail(
            decisions=[{"text": base["text"], "status": "accepted"}], version=2,
            source_task="t_svod2"))
        for number in (3, 4, 5):
            res = ingest_mod.ingest_request(self.cfg, self.cafe, make_detail(
                decisions=[{"text": "Возврат за наш счёт (q_f57d9472) — принято"}],
                version=number, source_task="t_svod%d" % number))
            self.assertEqual(res["added_counts"].get("decisions", 0), 0,
                             "обновление свода не создаёт решений (Д57)")
        rows = self.decisions()
        self.assertEqual(len(rows), 1, "одна тема — одна запись: %r" % rows)
        self.assertEqual(rows[0]["status"], "accepted")
        self.assertEqual(rows[0]["q_id"], "q_f57d9472")

    def test_status_only_record_never_creates_a_decision(self):
        ingest_mod.ingest_request(self.cfg, self.cafe, make_detail(
            decisions=[{"text": "Стирка деликатных вещей — отдельная цена",
                        "status": "proposed"}]))
        before = len(self.decisions())
        res = ingest_mod.ingest_request(self.cfg, self.cafe, make_detail(
            decisions=[{"id": "d_00000000", "status": "accepted"}], version=2,
            source_task="t_svod2"))
        self.assertEqual(res["added_counts"].get("decisions", 0), 0)
        self.assertEqual(len(self.decisions()), before)

    def test_status_only_record_updates_known_decision(self):
        ingest_mod.ingest_request(self.cfg, self.cafe, make_detail(
            decisions=[{"text": "Стирка деликатных вещей — отдельная цена",
                        "status": "proposed"}]))
        known = self.decisions()[0]
        ingest_mod.ingest_request(self.cfg, self.cafe, make_detail(
            decisions=[{"id": known["id"], "status": "accepted"}], version=2,
            source_task="t_svod2"))
        rows = self.decisions()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "accepted")

    def test_backlog_has_no_waiting_echo(self):
        ingest_mod.ingest_request(self.cfg, self.cafe, make_detail(
            decisions=[{"text": "Возврат за наш счёт (q_f57d9472) — принято"}]))
        items = [item for item in ingest_mod.backlog_view(self.cfg, "cafe")["items"]
                 if item["kind"] == "decision"]
        self.assertEqual(len(items), 1)
        self.assertNotEqual(items[0]["status"], "open", "принятая строка не «ждёт вас»")


class EchoDecisionViewTest(unittest.TestCase):
    def test_answer_to_question_closes_the_linked_decision(self):
        decision = {"id": "d_1", "text": "Возврат за наш счёт", "status": "proposed",
                    "q_id": "q_f57d9472"}
        answers = {"q_f57d9472": {"text": "Да, за наш счёт", "at": AT, "answered": True,
                                  "status": "sent", "question_text": "Кто платит за возврат?"}}
        record = answers_mod.decision_record_for(decision, answers)
        self.assertIsNotNone(record, "ответ на вопрос должен закрывать связанное решение")
        view = answers_mod.apply_decision(dict(decision), record)
        self.assertEqual(view["status"], "accepted")
        self.assertFalse(view["open"])
        self.assertEqual(view["status_label"], "принято вами — ответом на вопрос")
        self.assertEqual(view["closed_by_question"], "q_f57d9472")
        self.assertFalse(view["needs_answer"])

    def test_unanswered_question_does_not_close(self):
        decision = {"id": "d_1", "text": "Возврат за наш счёт", "status": "proposed",
                    "q_id": "q_f57d9472"}
        self.assertIsNone(answers_mod.decision_record_for(
            decision, {"q_f57d9472": {"answered": False, "status": "waiting_explanation"}}))

    def test_collapse_echoes_keeps_one_theme(self):
        rows = view_mod.decisions({"decisions": [
            {"text": "Набор 4 капсулы = 55 R$", "status": "proposed", "q_id": "q_aaaa"},
            {"text": "Набор 4 капсулы = 55 R$ — принято", "status": "accepted", "q_id": "q_aaaa"},
            {"text": "Срок годности не указываем", "status": "proposed"},
        ]}, "t_a1", AT)
        by_text = {row["text"]: row for row in rows}
        self.assertEqual(len(rows), 3)
        winner = by_text["Набор 4 капсулы = 55 R$ — принято"]
        self.assertEqual(winner["status"], "accepted")
        echo = by_text["Набор 4 капсулы = 55 R$"]
        self.assertEqual(echo["status"], "superseded")
        self.assertTrue(echo["echo"])
        self.assertEqual(echo["echo_of"], winner["id"])
        self.assertNotEqual(by_text["Срок годности не указываем"]["status"], "superseded")


class BacklogLeftoversTest(unittest.TestCase):
    def view(self, items):
        return {"room": "laundry", "items": items, "counts": {}, "sections": {}}

    def test_frozen_task_leftovers_are_separate(self):
        items = [
            {"id": "t_old:d_1", "kind": "decision", "text": "Набор 4 капсулы = 55 R$",
             "status": "open", "source_request": "t_old", "source_title": "Старая задача"},
            {"id": "t_old:q_1", "kind": "open_question", "text": "Кто платит за возврат?",
             "status": "open", "source_request": "t_old", "source_title": "Старая задача"},
            {"id": "t_live:q_9", "kind": "open_question", "text": "Какой срок приёмки?",
             "status": "open", "source_request": "t_live", "source_title": "Живая задача"},
        ]
        view = answers_mod.backlog_overlay(
            self.view(items), [],
            {"t_old": {"status": "done", "accepted": True},
             "t_live": {"status": "blocked", "accepted": False}})
        ids = [item["id"] for item in view["items"]]
        self.assertEqual(ids, ["t_live:q_9"])
        self.assertEqual(view["closed_leftovers"]["count"], 2)
        self.assertEqual({row["id"] for row in view["closed_leftovers"]["items"]},
                         {"t_old:d_1", "t_old:q_1"})
        self.assertEqual(view["counts"]["total"], 1)

    def test_archived_task_is_closed_too(self):
        items = [{"id": "t_old:d_1", "kind": "decision", "text": "Срок 3 дня",
                  "status": "open", "source_request": "t_old"}]
        view = answers_mod.backlog_overlay(self.view(items), [],
                                          {"t_old": {"status": "archived"}})
        self.assertEqual(view["items"], [])
        self.assertEqual(view["closed_leftovers"]["count"], 1)

    def test_duplicate_decisions_are_merged_by_theme(self):
        items = [
            {"id": "t_live:d_1", "kind": "decision", "text": "Набор 4 капсулы = 55 R$",
             "status": "open", "source_request": "t_live"},
            {"id": "t_live:d_2", "kind": "decision", "text": "Набор 4 капсулы = 55 R$ — принято",
             "status": "open", "source_request": "t_live"},
        ]
        view = answers_mod.backlog_overlay(self.view(items), [], {})
        decisions = [item for item in view["items"] if item["kind"] == "decision"]
        self.assertEqual(len(decisions), 1)
        self.assertEqual(decisions[0]["status"], "done")
        self.assertIn("t_live:d_1", decisions[0]["aliases"])


class CleanupToolTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tr-w32-clean-")
        self.tmp = Path(self._tmp.name)
        self.state = self.tmp / "data" / "state" / "laundry"
        self.state.mkdir(parents=True)
        self.path = self.state / "decisions.json"
        self.path.write_text(json.dumps({"room": "laundry", "updated_at": 1, "decisions": [
            {"id": "t_a1:d_1", "text": "Набор 4 капсулы = 55 R$", "status": "proposed",
             "source_request": "t_a1"},
            {"id": "t_a1:d_2", "text": "Набор 4 капсулы = 55 R$ — принято", "status": "proposed",
             "source_request": "t_a1"},
            {"id": "t_a1:d_3", "text": "Срок годности не указываем", "status": "proposed",
             "source_request": "t_a1"},
        ]}, ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_dry_run_writes_nothing(self):
        before = self.path.read_bytes()
        code = cleanup.main(["--data-dir", str(self.tmp / "data")])
        self.assertEqual(code, 0)
        self.assertEqual(self.path.read_bytes(), before)
        plan = cleanup.plan_room(self.path)
        self.assertEqual(plan["changes"], 1)
        self.assertEqual(plan["items"][0]["id"], "t_a1:d_1")

    def test_apply_needs_explicit_data_dir(self):
        self.assertEqual(cleanup.main(["--apply"]), 2)

    def test_apply_refuses_live_data_dir(self):
        self.assertEqual(cleanup.main(["--apply", "--data-dir", str(cleanup.LIVE_DATA)]), 3)

    def test_apply_marks_echoes_on_a_copy(self):
        code = cleanup.main(["--data-dir", str(self.tmp / "data"), "--apply"])
        self.assertEqual(code, 0)
        rows = json.loads(self.path.read_text(encoding="utf-8"))["decisions"]
        by_id = {row["id"]: row for row in rows}
        # «— принято» — настоящий статус: главной становится эта строка
        self.assertEqual(by_id["t_a1:d_2"]["status"], "accepted")
        self.assertEqual(by_id["t_a1:d_1"]["status"], "superseded")
        self.assertTrue(by_id["t_a1:d_1"]["echo"])
        self.assertTrue(any(path.name.startswith("decisions.json.bak-")
                            for path in self.state.iterdir()))

    # P2: боевой каталог — по приметам содержимого, а не по глубине дерева
    def test_live_dir_is_recognised_by_markers(self):
        nested = self.tmp / "outer" / "team-room-dev" / "data"
        nested.mkdir(parents=True, exist_ok=True)
        for name in cleanup.LIVE_MARKERS:
            target = nested / name
            if name.endswith(".json"):
                target.write_text("{}", encoding="utf-8")
            else:
                target.mkdir(parents=True, exist_ok=True)
        self.assertTrue(cleanup.is_live(nested), "копия глубже не узнала боевой каталог")
        self.assertTrue(cleanup.is_live(nested / "state"))
        self.assertFalse(cleanup.is_live(self.tmp / "data"))
        self.assertEqual(cleanup.main(["--apply", "--data-dir", str(nested)]), 3)


class DecisionTextTrimmerTests(unittest.TestCase):
    """P2: триммер снимает служебные скобки, но не содержательные."""

    def test_service_parens_are_removed(self):
        self.assertEqual(meta_mod.decision_text("Менять поставщика (предложено)"), "Менять поставщика")
        self.assertEqual(meta_mod.decision_text("Менять поставщика (статус: принято)"), "Менять поставщика")
        self.assertEqual(meta_mod.decision_text("Менять поставщика (q_f57d9472)"), "Менять поставщика")
        self.assertEqual(meta_mod.decision_text("Менять поставщика — принято"), "Менять поставщика")

    def test_substantive_parens_survive(self):
        text = "Сократить меню (решение по срокам: до пятницы)"
        self.assertEqual(meta_mod.decision_text(text), text)
        text = "Заменить витрину (статус витрины — как у соседа)"
        self.assertEqual(meta_mod.decision_text(text), text)


if __name__ == "__main__":
    unittest.main()
