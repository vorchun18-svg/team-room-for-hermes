"""F5 волны 34 (C-13): «не знаю» — отложенный вопрос, а не «отвечен».

Дефект (нашёл F2): в детали задачи вопрос с ответом «не знаю» уже был
`answer_state: postponed`, но вкладка «От вас нужно» читала статус через
`answers.question_state` и показывала «отвечен» — вопрос молча закрывался.

Проверяем поведение, не слова:
* `question_state` для записи «не знаю» и для обычного «Отложить» — postponed,
  не answered; истёкший срок «Отложить» — снова open;
* вкладка: пункт остаётся видимым (`status: open`) с явной пометкой «отложено»,
  но не считается «ждёт ответа» (`needs_answer: false`);
* живой путь: ответ «не знаю» → postponed; «Решить сейчас» (restore) возвращает
  вопрос в работу; ответ «нет» по-прежнему окончательный.

Только песочница `tests.helpers.Sandbox` (через `tests.test_answers._Base`).
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.answers as answers_mod          # noqa: E402
from tests.test_answers import ROOM, _Base    # noqa: E402


class QuestionStateTests(unittest.TestCase):
    """`answers.question_state`: «не знаю» — не ответ."""

    def test_unknown_answer_is_postponed_not_answered(self):
        state = answers_mod.question_state(
            {"status": "postponed", "answer_unknown": True, "text": "не знаю", "at": 100})
        self.assertEqual(state["state"], "postponed")
        self.assertFalse(state["answered"])
        self.assertIn("отложено", state["label"])
        self.assertTrue(state.get("postponed"))

    def test_ordinary_postpone_is_postponed(self):
        state = answers_mod.question_state(
            {"status": "postponed", "text": "", "at": 100, "postpone_until": 4_000_000_000})
        self.assertEqual(state["state"], "postponed")
        self.assertFalse(state["answered"])

    def test_expired_postpone_returns_open(self):
        state = answers_mod.question_state(
            {"status": "postponed", "text": "", "at": 100, "postpone_until": 101})
        self.assertEqual(state["state"], "open")
        self.assertFalse(state["answered"])

    def test_legacy_unknown_record_is_postponed(self):
        """Запись до волны 34: `status: sent`, но текст «не знаю» — не ответ."""
        state = answers_mod.question_state(
            {"status": "sent", "answered": True, "text": "не знаю", "at": 100})
        self.assertEqual(state["state"], "postponed")
        self.assertFalse(state["answered"])

    def test_legacy_normal_answer_stays_answered(self):
        state = answers_mod.question_state(
            {"status": "sent", "answered": True, "text": "Да, оформлен 12.11", "at": 100})
        self.assertEqual(state["state"], "sent")
        self.assertTrue(state["answered"])


class BacklogOverlayTests(unittest.TestCase):
    """«От вас нужно»: отложенный вопрос виден, но не «закрыт»."""

    TEXT = "Брать ли грузовой тариф на первую партию?"

    def _overlay(self, record):
        item = {"id": "r1:q1", "kind": "open_question", "text": self.TEXT,
                "status": "open", "source_request": "r1"}
        records = [{"root_id": "r1", "answers": {"q1": record}}]
        out = answers_mod.backlog_overlay({"items": [item]}, records)
        return out["items"][0]

    def test_unknown_stays_visible_with_postponed_label(self):
        got = self._overlay({"text": "не знаю", "at": 100, "answered": False,
                             "status": "postponed", "answer_unknown": True,
                             "question_text": self.TEXT})
        self.assertEqual(got["status"], "open", "вопрос не должен закрываться")
        self.assertEqual(got["answer_state"], "postponed")
        self.assertFalse(got["needs_answer"], "отложенный не «ждёт вас сейчас»")
        self.assertIn("отложено", got["state_label"])

    def test_answer_still_closes_question(self):
        got = self._overlay({"text": "Нет, не берём", "at": 100, "answered": True,
                             "status": "sent", "question_text": self.TEXT})
        self.assertEqual(got["status"], "done")
        self.assertEqual(got["answer_state"], "sent")


class UnknownAnswerApiTests(_Base):
    """Живой путь: ответ «не знаю» → отложено; «Решить сейчас» → снова open."""

    def _backlog_item(self, rid: str) -> dict:
        status, view, _ = self.app.dispatch("GET", "/api/rooms/%s/backlog" % ROOM, {}, {})
        self.assertEqual(status, 200, view)
        for item in view.get("items") or []:
            if (str(item.get("source_request") or "") == rid
                    and str(item.get("kind") or "") in ("open_question", "future_question")):
                return item
        self.fail("вопроса запроса %s нет во вкладке: %r"
                  % (rid, [(i.get("text"), i.get("source_request"), i.get("kind"),
                            i.get("id")) for i in view.get("items") or []]))

    def test_unknown_answer_is_postponed_everywhere(self):
        rid = self.rid(question="Брать ли грузовой тариф на первую партию груза?")
        question = self.question_of(rid)
        status, payload, _ = self.answer(rid, question["id"], "не знаю")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["answer"]["state"], "postponed")
        self.assertIn("отложено", payload["answer"]["label"])
        # деталь задачи: не ответ, вопрос открыт
        after = self.question_of(rid)
        self.assertEqual(after["answer_state"], "postponed")
        self.assertFalse(after["answered"])
        # вкладка «От вас нужно»: виден, помечен, не «ждёт ответа»
        item = self._backlog_item(rid)
        self.assertEqual(item["status"], "open")
        self.assertEqual(item["answer_state"], "postponed")
        self.assertFalse(item["needs_answer"])
        self.assertIn("отложено", item["state_label"])

    def test_solve_now_returns_question_to_work(self):
        rid = self.rid(question="Добавлять ли второй грузовой маршрут в этом месяце?")
        question = self.question_of(rid)
        self.assertEqual(self.answer(rid, question["id"], "пока не знаю")[0], 200)
        status, payload, _ = self.actions(
            rid, action="restore", target={"kind": "question", "id": question["id"]})
        self.assertEqual(status, 200, payload)
        after = self.question_of(rid)
        self.assertFalse(after["answered"])
        self.assertEqual(after["answer_state"], "open")
        item = self._backlog_item(rid)
        self.assertEqual(item["status"], "open")
        self.assertTrue(item["needs_answer"])

    def test_no_remains_a_final_answer(self):
        rid = self.rid(question="Нужен ли второй склад под грузоперевозки?")
        question = self.question_of(rid)
        status, payload, _ = self.answer(rid, question["id"], "Пока нет")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["answer"]["state"], "sent")
        item = self._backlog_item(rid)
        self.assertEqual(item["status"], "done")
        self.assertEqual(item["answer_state"], "sent")


if __name__ == "__main__":
    unittest.main()
