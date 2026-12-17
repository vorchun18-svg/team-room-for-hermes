# -*- coding: utf-8 -*-
"""W38-P2 (K3, Д119 + Д101): привратник вопросов — без вызова LLM.

Проверяется:

* нормализация текста, лёгкий стемминг, Жаккар/косинус триграмм, порог;
* понятность (clear): суть ≥ N, «зачем» (why/фраза), без «см. свод/выше/как в п.»;
* вердикты ``assess``: ok / unclear / duplicate / answered, лог причин;
* ``reassess``: большое сообщение владельца закрывает вопрос по части текста,
  сомнительное даёт ``suggest_close``, «не знаю» не закрывает;
* ``GET /api/requests/{id}``: ``questions_open`` (варианты с recommended,
  рекомендация, linked/asks_count), ``questions_closed_auto``,
  ``questions_returned`` («Вопрос непонятен: …» автору), счётчики;
* дубль не создаёт второй вопрос: привязка к основному, ответ уходит
  привязанной карточке комментарием;
* действия ``reopen`` / ``confirm_close``.

Данные нейтральные (химчистка/кофейня), песочница ``tests.helpers.Sandbox``.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.answers as answers_mod          # noqa: E402
import server.contract as contract_mod        # noqa: E402
import server.question_gate as gate           # noqa: E402
import server.questions as questions_mod      # noqa: E402
import server.registry as registry            # noqa: E402
from tests.helpers import Sandbox, SimAgents  # noqa: E402
from tests.test_answers import _Base, _record  # noqa: E402

ROOM = "cafe"
LEAD = "team-director"
GOOD_WHY = "От этого зависит цена доставки в прайсе."
GOOD_Q = "Доставка на старте: только самовывоз или сразу курьер по городу?"
REPEAT_Q = "Доставка на старте: самовывоз или курьер по городу?"
UNCLEAR_Q = "Как в п. 3 доставляем на старте?"


class _FakeCfg:
    def __init__(self, base: Path):
        self.state_dir = base / "state"
        self.sandbox = True


class GatePureTests(unittest.TestCase):
    """Чистые правила привратника: без сети, без доски, без моделей."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="qgate-")
        self.cfg = _FakeCfg(Path(self.tmp))

    def test_normalize_and_terms(self):
        self.assertEqual(gate.normalize("  Ёлка, ДОМ!  "), "елка дом")
        first = gate.terms("Доставка на старте: курьер по городу?")
        second = gate.terms("доставка на старте курьер по городу")
        self.assertEqual(first, second)
        self.assertNotIn("на", first)
        self.assertEqual(gate.jaccard(first, second), 1.0)
        self.assertGreater(gate.trigram_cosine("доставка на старте", "доставка на старте"), 0.99)

    def test_same_question_reworded_and_opposites(self):
        same, detail = gate.same_question(
            "Считать ваше сообщение командой на push ветки platform/b3 в закрытый репозиторий (1.1)?",
            "Подтверждаете push platform/b3 в закрытый GitHub (1.1)?")
        self.assertTrue(same, detail)
        self.assertTrue(gate.same_question("Доставка на старте: самовывоз или курьер по городу?",
                                           "Доставка на старте: только самовывоз или сразу курьер по городу?")[0])
        self.assertFalse(gate.same_question("Доставка на старте бесплатная?",
                                            "Доставка на старте платная?")[0])
        self.assertFalse(gate.same_question("Включать доставку в чек?",
                                            "Не включать доставку в чек?")[0])
        self.assertFalse(gate.same_question("Цена 210?", "Цена 250?")[0])

    def test_threshold_is_configurable(self):
        left = "Что делать с лимитом модели тестера (3.2-a, HTTP 402)?"
        right = "Что делать с тестером: лимит модели останавливает 60 из 61 запуска"
        high, detail_high = gate.same_question(left, right, threshold=0.99)
        low, detail_low = gate.same_question(left, right, threshold=0.1)
        self.assertTrue(low, detail_low)
        self.assertFalse(high, detail_high)
        stored = gate.set_settings(self.cfg, "cafe", threshold=0.9, min_text=10)
        self.assertEqual(stored["threshold"], 0.9)
        self.assertEqual(gate.get_settings(self.cfg, "cafe")["min_text"], 10)

    def test_clear_check_sufficiency_why_and_vague_refs(self):
        ok, issues = gate.clear_check({"text": GOOD_Q, "why": GOOD_WHY})
        self.assertTrue(ok, issues)
        ok, issues = gate.clear_check({"text": "Да?"})
        self.assertFalse(ok)
        self.assertTrue(any("Слишком коротко" in item for item in issues), issues)
        self.assertTrue(any("зачем" in item for item in issues), issues)
        # «зачем» фразой в тексте — тоже годится
        ok, issues = gate.clear_check(
            {"text": "Берём курьера на старте, чтобы успевать к обеду?"})
        self.assertTrue(ok, issues)
        ok, issues = gate.clear_check({"text": "Как в п. 3 доставляем заказ?",
                                       "why": "Нужно для цены."})
        self.assertFalse(ok)
        self.assertTrue(any("Ссылка" in item for item in issues), issues)
        ok, issues = gate.clear_check({"text": "Смотрим свод: что делаем с доставкой?",
                                       "why": "Нужно для цены."})
        self.assertFalse(ok)

    def test_assess_verdicts_and_log(self):
        existing = [{"id": "q_old", "text": GOOD_Q, "answered": False, "blocking": True,
                     "source": "card"},
                    {"id": "q_done", "text": "Установить WSL2 и Docker Desktop по шагам?",
                     "answered": True, "answer": "Готово, всё установлено.",
                     "answered_at": 100, "answer_state": "applied"}]
        res = gate.assess(self.cfg, "cafe", "t_1",
                          {"id": "q_new", "text": REPEAT_Q, "why": GOOD_WHY},
                          {"questions": existing})
        self.assertEqual(res["verdict"], "duplicate")
        self.assertEqual(res["duplicate_of"], "q_old")
        res = gate.assess(self.cfg, "cafe", "t_1",
                          {"id": "q_new", "text": "Установить WSL2 и Docker Desktop по шагам?",
                           "why": GOOD_WHY}, {"questions": existing})
        self.assertEqual(res["verdict"], "answered")
        self.assertTrue(res["answered_by"]["excerpt"])
        res = gate.assess(self.cfg, "cafe", "t_1",
                          {"id": "q_short", "text": "Да?"}, {"questions": existing})
        self.assertEqual(res["verdict"], "unclear")
        self.assertTrue(res["issues"])
        res = gate.assess(self.cfg, "cafe", "t_1",
                          {"id": "q_fresh", "text": "Ставим вывеску световую или простую?",
                           "why": "От вывески зависит срок открытия."}, {"questions": existing})
        self.assertEqual(res["verdict"], "ok")
        log = gate.log_path(self.cfg, "cafe")
        self.assertTrue(log.exists())
        entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
        self.assertGreaterEqual(len(entries), 4)
        self.assertTrue(all(item.get("verdict") for item in entries))

    def test_assess_answered_by_owner_message(self):
        res = gate.assess(
            self.cfg, "cafe", "t_1",
            {"id": "q_new", "text": "Доставка на старте бесплатная?", "why": GOOD_WHY},
            {"questions": [], "messages": [
                {"kind": "message", "message_id": "c7",
                 "text": "Доставка на старте бесплатная, да."}]})
        self.assertEqual(res["verdict"], "answered")
        self.assertEqual(res["answered_by"]["message_id"], "c7")

    def test_match_answer_big_message_and_unknown(self):
        question = {"id": "q_1", "text": "Доставка на старте: только самовывоз или сразу "
                                         "курьер по городу?"}
        text = ("Доставка на старте: курьер по городу. "
                "Доставка на старте — вопрос решён.")
        found = gate.match_answer(question, text, gate.get_settings(self.cfg, "cafe"))
        self.assertEqual(found["level"], "confident")
        self.assertIn("курьер", found["excerpt"].lower())
        self.assertIsNone(gate.match_answer(question, "Не знаю", gate.get_settings(self.cfg, "cafe")))
        # чужой вопрос с «?» не считается ответом
        found2 = gate.match_answer(
            question, "Доставка на старте: самовывоз или курьер по городу?",
            gate.get_settings(self.cfg, "cafe"))
        self.assertIsNone(found2)

    def test_reassess_after_new_svod_and_spec_version(self):
        question = {"id": "q_1", "text": GOOD_Q, "why": GOOD_WHY, "answered": False}
        state = gate.read_state(self.cfg, "cafe")
        req = gate._ensure_req(state, "t_3")
        req["questions"]["q_1"] = dict(question, card_id="t_3", agent=LEAD)
        gate.write_state(self.cfg, "cafe", state)
        # первое чтение запоминает версию как базу — вопрос не закрывается
        detail1 = {"synthesis": {"version": 1, "text_md": "Свод версии 1."}}
        out1 = gate.reassess_detail(self.cfg, "cafe", "t_3", detail1)
        self.assertEqual(out1["closed"], [])
        # новая версия свода содержит строку-ответ, но это текст агента/свода,
        # а не ответ владельца: авто-закрытия нет, только подсказка «закрыть?»
        detail2 = {"synthesis": {"version": 2, "text_md": "Доставка на старте: курьер по городу."}}
        out2 = gate.reassess_detail(self.cfg, "cafe", "t_3", detail2)
        self.assertEqual(out2["closed"], [])
        self.assertEqual(len(out2["suggested"]), 1)
        state2 = gate.read_state(self.cfg, "cafe")
        self.assertIn("q_1", state2["requests"]["t_3"]["suggest_close"])
        self.assertNotIn("q_1", state2["requests"]["t_3"]["closed_auto"])

    def test_blocking_and_yes_no_need_explicit_owner_answer(self):
        settings = gate.get_settings(self.cfg, "cafe")
        question = {"id": "q_d", "blocking": True,
                    "text": "Подтвердить: вызываем Docker по полному пути, пока PATH git-bash не исправлен?"}
        quote = "- Docker вызываем по полному пути, пока PATH git-bash не исправлен."
        found = gate.match_answer(question, quote, settings)
        self.assertEqual(found["level"], "suggest", "цитата без «да/нет» — не ответ")
        found = gate.match_answer(question, "Да, вызываем Docker по полному пути, пока PATH git-bash не исправлен.", settings)
        self.assertEqual(found["level"], "confident")
        found = gate.match_answer(question, "Нет, не вызываем Docker по полному пути.", settings)
        self.assertEqual(found["level"], "confident")
        # «да/нет» без флага blocking: удаление — явный вопрос да/нет
        q2 = {"id": "q_w", "blocking": False,
              "text": "Удалить 10 влитых worktree по списку из карточки t_28e34b3b?"}
        self.assertEqual(gate.match_answer(q2, "Да, удалять", settings)["level"], "confident")
        self.assertEqual(gate.match_answer(q2, "Нет, не удалять", settings)["level"], "confident")
        self.assertEqual(gate.match_answer(
            q2, "Удалить 10 влитых worktree по списку из карточки t_28e34b3b.", settings)["level"],
            "suggest")

    def test_reassess_svod_and_decision_never_autoclose(self):
        q = {"id": "q_s", "text": GOOD_Q, "why": GOOD_WHY, "answered": False}
        out = gate.reassess(self.cfg, "cafe", "t_s1",
                            {"kind": "svod", "message_id": "svod-v31",
                             "text": GOOD_Q.rstrip("?") + ", да."},
                            questions=[q])
        self.assertEqual(out["closed"], [])
        self.assertEqual(len(out["suggested"]), 1)
        out2 = gate.reassess(self.cfg, "cafe", "t_s2",
                             {"kind": "decision", "message_id": "d_1",
                              "text": GOOD_Q.rstrip("?") + ", да."},
                             questions=[q])
        self.assertEqual(out2["closed"], [])
        self.assertEqual(len(out2["suggested"]), 1)
        # текст владельца с явным «да» — закрывает
        out3 = gate.reassess(self.cfg, "cafe", "t_s3",
                             {"kind": "message", "message_id": "c1",
                              "author": "mikhail",
                              "text": GOOD_Q.rstrip("?") + ", да."},
                             questions=[q])
        self.assertEqual(len(out3["closed"]), 1)

    def test_attach_restores_false_svod_autoclose(self):
        question = {"id": "q_restore", "text": GOOD_Q, "why": GOOD_WHY,
                    "answered": False, "blocking": False, "source": "card"}
        state = gate.read_state(self.cfg, "cafe")
        req = gate._ensure_req(state, "t_rest")
        req["questions"]["q_restore"] = dict(question, card_id="t_rest", agent=LEAD)
        req["closed_auto"]["q_restore"] = {
            "id": "q_restore", "text": GOOD_Q,
            "closed_by": {"message_id": "svod-v31", "at": 100, "excerpt": "свод"},
            "reason": "answer_in_svod", "at": 101}
        gate.write_state(self.cfg, "cafe", state)
        detail = {"id": "t_rest", "open_questions": [dict(question)]}
        gate.attach(detail, room_id="cafe", cfg=self.cfg, deliver=False)
        self.assertIn("q_restore", [q["id"] for q in detail["questions_open"]])
        self.assertNotIn("q_restore", [q["id"] for q in detail["questions_closed_auto"]])
        state2 = gate.read_state(self.cfg, "cafe")
        self.assertIn("svod-v31", state2["requests"]["t_rest"]["reopened"]["q_restore"])

    def test_blocked_card_keeps_question_open_and_warns(self):
        card = "t_aaaa1111"
        question = {"id": "q_block", "text": "Удалить 10 влитых worktree по списку из карточки %s?" % card,
                    "why": "Без «да» не удаляю.", "answered": False, "blocking": False,
                    "source": "card"}
        detail = {
            "id": "t_blk", "tree": [{"id": card, "status": "blocked", "title": "Уборка",
                                     "summary_md": "жду «да» на удаление worktree"}],
            "open_questions": [dict(question)],
            "thread": [{"id": "c1", "author_kind": "mikhail", "author": "mikhail",
                        "text": "Да, удалять", "at": 100}],
        }
        gate.attach(detail, room_id="cafe", cfg=self.cfg, deliver=False)
        self.assertIn("q_block", [q["id"] for q in detail["questions_open"]],
                      "связанная карточка blocked — вопрос не закрыт молча")
        self.assertFalse(detail["questions_closed_auto"])
        row = detail["questions_open"][0]
        self.assertEqual((row.get("blocked_card") or {}).get("id"), card)
        self.assertTrue(row.get("suggest_close"), "совпадение дало только подсказку")
        self.assertEqual(gate.related_blocked(question, detail)["id"], card)

    def test_match_answer_approval_phrase(self):
        question = {"id": "q_plan", "text": "Пункт плана: принять рекомендации руководителя "
                                           "по статусам, роли владельца, отмене после "
                                           "«Я оплатил» и тесту-стражу?"}
        text = ("Я согласен со всеми твоими решениями. По Q5 я тоже подтверждаю. "
                "Короче, все твои рекомендации я принимаю, делаю в соответствии с ними.")
        found = gate.match_answer(question, text, gate.get_settings(self.cfg, "cafe"))
        self.assertEqual(found["level"], "confident")

    def test_reassess_closes_suggests_and_reopen(self):
        q = {"id": "q_1", "text": "Доставка на старте: только самовывоз или сразу курьер по городу?",
             "why": GOOD_WHY, "answered": False}
        out = gate.reassess(self.cfg, "cafe", "t_1",
                            {"kind": "message", "message_id": "c10",
                             "text": "Курьер по городу на старте, доставка работает."},
                            questions=[q])
        self.assertEqual(len(out["closed"]), 1)
        self.assertEqual(out["closed"][0]["closed_by"]["message_id"], "c10")
        self.assertEqual(out["closed"][0]["reason"], "answer_in_message")
        state = gate.read_state(self.cfg, "cafe")
        self.assertIn("q_1", state["requests"]["t_1"]["closed_auto"])
        # возврат: вопрос снова открыт и это же сообщение его не закрывает
        back = gate.reopen(self.cfg, "cafe", "t_1", "q_1")
        self.assertTrue(back["reopened"])
        again = gate.reassess(self.cfg, "cafe", "t_1",
                              {"kind": "message", "message_id": "c10",
                               "text": "Курьер по городу на старте, доставка работает."},
                              questions=[q])
        self.assertEqual(again["closed"], [])
        # сомнительное — подсказка, потом подтверждение кнопкой
        q2 = {"id": "q_2", "text": "Доставка на старте: только самовывоз или сразу курьер по городу?",
              "why": GOOD_WHY, "answered": False}
        sug = gate.reassess(self.cfg, "cafe", "t_2",
                            {"kind": "message", "message_id": "c11",
                             "text": "Доставка на старте? Подумаем, обсудим позже."},
                            questions=[q2])
        self.assertEqual(len(sug["closed"]), 0)
        self.assertEqual(len(sug["suggested"]), 1)
        state = gate.read_state(self.cfg, "cafe")
        self.assertIn("q_2", state["requests"]["t_2"]["suggest_close"])
        res = gate.confirm_close(self.cfg, "cafe", "t_2", "q_2")
        self.assertTrue(res["confirmed"])
        self.assertEqual(res["closed"]["closed_by"]["message_id"], "c11")
        self.assertEqual(res["closed"]["reason"], "confirmed_close")


class QuestionGateApiTests(_Base):
    """Сквозь настоящие маршруты приложения: деталь, сообщение, ответ, кнопки."""

    @classmethod
    def setUpClass(cls):
        cls._old_deliver = os.environ.get("TEAMROOM_GATE_DELIVER")
        os.environ["TEAMROOM_GATE_DELIVER"] = "1"
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        try:
            super().tearDownClass()
        finally:
            if cls._old_deliver is None:
                os.environ.pop("TEAMROOM_GATE_DELIVER", None)
            else:
                os.environ["TEAMROOM_GATE_DELIVER"] = cls._old_deliver

    def setUp(self):
        super().setUp()
        try:
            gate.state_path(self.cfg, ROOM).unlink()
        except OSError:
            pass
        try:
            gate.log_path(self.cfg, ROOM).unlink()
        except OSError:
            pass

    def _request(self, questions, title="Химчистка на районе", text="Собери план стирки"):
        root = self.sa.card(text, LEAD, status="running")
        metadata = {"open_questions": questions, "next_steps": [],
                    "stage": {"current": "start",
                              "phases": [{"id": "start", "title": "Старт",
                                          "status": "active", "note": ""}]}}
        self.sa.finish(root, "План собран, нужны ответы.", metadata)
        registry.add_request(self.cfg, ROOM, _record(root, title=title, text=text))
        return root

    def _ask(self, **extra):
        question = {"text": GOOD_Q, "why": GOOD_WHY, "blocking": True,
                    "asked_at": 1797520000, "recommendation": "o1",
                    "options": [{"id": "o1", "label": "Курьер по городу",
                                 "recommended": True, "consequence": "Быстрее, но дороже"},
                                {"id": "o2", "label": "Самовывоз",
                                 "consequence": "Дешевле, клиент едет сам"}]}
        question.update(extra)
        return question

    def test_detail_has_gate_fields_and_returns_unclear_to_author(self):
        rid = self._request([
            self._ask(),
            {"text": REPEAT_Q, "why": "Уточняем канал доставки."},
            {"text": UNCLEAR_Q, "why": "Нужно для расчёта цены."},
            {"text": "Вывеска световая или простая?", "why": "От этого зависит срок открытия."},
        ])
        detail = self.detail(rid)
        opened = detail["questions_open"]
        texts = [q["text"] for q in opened]
        self.assertIn(GOOD_Q, texts)
        self.assertNotIn(REPEAT_Q, texts, "дубль привязан, второй карточки нет")
        self.assertNotIn(UNCLEAR_Q, texts, "непонятный вопрос не показан владельцу")
        primary = next(q for q in opened if q["text"] == GOOD_Q)
        self.assertEqual(primary["why"], GOOD_WHY)
        self.assertEqual(primary["from"], LEAD)
        self.assertTrue(primary["clear"])
        self.assertEqual(primary["clear_issues"], [])
        self.assertEqual(primary["options"][0]["id"], "o1")
        self.assertTrue(primary["options"][0]["recommended"])
        self.assertFalse(primary["options"][1]["recommended"])
        self.assertEqual(primary["recommendation"], "Курьер по городу")
        self.assertTrue(primary["source"])
        self.assertEqual(primary["asks_count"], 2)
        self.assertEqual(len(primary["linked"]), 1)
        self.assertTrue(primary["linked"][0]["card_id"])
        self.assertEqual(primary["asked_at"], 1797520000)
        self.assertIn("id", primary)
        # непонятный вопрос возвращён автору комментарием
        returned = detail["questions_returned"]
        self.assertEqual([q["id"] for q in returned], [q["id"] for q in returned if q["text"] == UNCLEAR_Q])
        item = returned[0]
        self.assertFalse(item["clear"])
        self.assertTrue(item["clear_issues"])
        self.assertIn("Вопрос непонятен:", item["comment"])
        comments = self.shim.comment_texts()
        self.assertTrue(any(text.startswith("Вопрос непонятен:") for text in comments), comments)
        # старые поля и счётчики совместимы, новые — есть
        self.assertTrue(detail.get("open_questions"))
        summary = detail["questions_summary"]
        self.assertEqual(summary["auto_closed"], 0)
        self.assertEqual(summary["linked_duplicates"], 1)
        self.assertEqual(summary["returned_unclear"], 1)
        self.assertEqual(summary["open"], 2)
        self.assertEqual(summary["blocking"], 1)
        self.assertIn("open", summary)
        self.assertIn("blocking", summary)
        # повторный GET не дублирует комментарий автору
        before = len([t for t in self.shim.comment_texts() if t.startswith("Вопрос непонятен:")])
        self.detail(rid)
        after = len([t for t in self.shim.comment_texts() if t.startswith("Вопрос непонятен:")])
        self.assertEqual(before, after)

    def test_message_owner_closes_big_answer_and_reopen_returns(self):
        rid = self._request([
            self._ask(),
            {"text": "Задать лимит бюджета на карточку?", "why": "Нужен стоп-кран."},
        ])
        detail = self.detail(rid)
        self.assertEqual(len(detail["questions_open"]), 2)
        status, payload, _ = self.app.dispatch(
            "POST", "/api/requests/%s/messages" % rid, {},
            {"text": "Доставка на старте: курьер по городу. "
                     "Задать лимит бюджета — да, 5000 токенов."})
        self.assertEqual(status, 201, payload)
        detail2 = self.detail(rid)
        self.assertEqual(detail2["questions_open"], [])
        closed = detail2["questions_closed_auto"]
        self.assertEqual(len(closed), 2, closed)
        for entry in closed:
            self.assertTrue(entry["closed_by"].get("message_id"))
            self.assertTrue(entry["closed_by"].get("excerpt"))
            self.assertTrue(entry.get("reason"))
            self.assertIn(entry["id"], [q["id"] for q in detail["questions_open"]])
        first_id = closed[0]["id"]
        status, reopened, _ = self.app.dispatch(
            "POST", "/api/requests/%s/questions/%s/reopen" % (rid, first_id), {}, {})
        self.assertEqual(status, 200, reopened)
        self.assertTrue(reopened["reopened"])
        detail3 = self.detail(rid)
        self.assertIn(first_id, [q["id"] for q in detail3["questions_open"]])
        self.assertNotIn(first_id, [e["id"] for e in detail3["questions_closed_auto"]])
        # то же сообщение больше не закрывает возвращённый вопрос
        detail4 = self.detail(rid)
        self.assertIn(first_id, [q["id"] for q in detail4["questions_open"]])

    def test_suggest_close_then_confirm(self):
        rid = self._request([self._ask()])
        detail = self.detail(rid)
        self.assertEqual(len(detail["questions_open"]), 1)
        status, payload, _ = self.app.dispatch(
            "POST", "/api/requests/%s/messages" % rid, {},
            {"text": "Доставка на старте? Подумаем, обсудим позже."})
        self.assertEqual(status, 201, payload)
        detail2 = self.detail(rid)
        opened = detail2["questions_open"]
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].get("suggest_close"), opened[0])
        self.assertTrue(opened[0]["suggest_close"].get("message_id"))
        self.assertTrue(opened[0]["suggest_close"].get("excerpt"))
        self.assertEqual(detail2["questions_summary"]["suggested_close"], 1)
        qid = opened[0]["id"]
        status, confirmed, _ = self.app.dispatch(
            "POST", "/api/requests/%s/questions/%s/confirm-close" % (rid, qid), {}, {})
        self.assertEqual(status, 200, confirmed)
        self.assertTrue(confirmed["confirmed"])
        detail3 = self.detail(rid)
        self.assertEqual(detail3["questions_open"], [])
        self.assertEqual(detail3["questions_closed_auto"][0]["id"], qid)
        self.assertEqual(detail3["questions_closed_auto"][0]["reason"], "confirmed_close")

    def test_linked_duplicate_gets_answer_comment(self):
        root = self._request([self._ask()])
        child = self.sa.card("Доставка: уточнить канал", "team-coder", status="running")
        # ребёнок в дереве задачи
        con = self.sa.connect()
        try:
            from tests.helpers import _insert
            _insert(con, "task_links", {"parent_id": child, "child_id": root})
            con.commit()
        finally:
            con.close()
        self.sa.finish(child, "Нужно уточнить доставку.", {
            "open_questions": [{"text": REPEAT_Q, "why": "Уточняем канал доставки."}]})
        detail = self.detail(root)
        opened = detail["questions_open"]
        self.assertEqual(len(opened), 1, opened)
        primary = opened[0]
        self.assertEqual(primary["asks_count"], 2)
        self.assertEqual([link.get("card_id") for link in primary["linked"]], [child])
        self.assertEqual(primary["linked"][0]["agent"], "team-coder")
        self.assertEqual(detail["questions_summary"]["linked_duplicates"], 1)
        self.shim.calls.clear()
        status, payload, _ = self.actions(root, action="answer", question_id=primary["id"],
                                          text="Курьер по городу, доставка на старте.")
        self.assertEqual(status, 200, payload)
        texts = [t for t in self.shim.comment_texts() if "ответ на общий вопрос" in t]
        self.assertTrue(texts, self.shim.comment_texts())
        self.assertIn(primary["id"], texts[0])
        self.assertIn("Курьер по городу", texts[0])
        # повтор того же ответа не дублирует доставку (идемпотентность)
        payload2 = self.detail(root)
        self.assertEqual(payload2["questions_summary"]["linked_duplicates"], 1)

    def test_dismiss_question_at_blocked_card_warns(self):
        root = self.sa.card("Собери план уборки", LEAD, status="running")
        blocked = self.sa.card("Уборка влитых worktree", "team-coder", status="running",
                               parent=root)
        con = self.sa.connect()
        try:
            con.execute("UPDATE tasks SET status='blocked', block_kind='needs_input', "
                        "last_failure_error=? WHERE id=?",
                        ("жду «да» на удаление 10 влитых worktree", blocked))
            con.commit()
        finally:
            con.close()
        from tests.test_answers import _record
        text = "Удалить 10 влитых worktree по списку из карточки %s?" % blocked
        metadata = {"open_questions": [{"text": text, "why": "Без «да» не удаляю.",
                                        "blocking": False}],
                    "next_steps": [], "stage": {"current": "start", "phases": []}}
        self.sa.finish(root, "План готов, жду ответа по уборке.", metadata)
        registry.add_request(self.cfg, ROOM, _record(root, title="Уборка", text="План уборки"))
        detail = self.detail(root)
        q = next(x for x in detail["questions_open"] if x["text"] == text)
        self.assertEqual((q.get("blocked_card") or {}).get("id"), blocked)
        status, payload, _ = self.actions(root, action="question_dismiss", question_id=q["id"])
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload.get("blocked_warning"))
        self.assertIn("Карточка всё ещё ждёт", payload.get("warning") or "")

    def test_contract_mentions_question_gate(self):
        full = contract_mod.questions_rule()
        short = contract_mod.questions_rule(short=True)
        self.assertIn("recommendation", full)
        self.assertIn("recommended", full)
        self.assertIn("см. свод", full)
        self.assertIn("Дубли по смыслу", full)
        self.assertIn("Не спрашивай заново", short)
        self.assertIn("привратник", short.lower())


if __name__ == "__main__":
    unittest.main()
