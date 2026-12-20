# -*- coding: utf-8 -*-
"""Волна 38, 1.15.2 — «Вопросы и одобрения»: согласие = ответ, привратник
одобрений, предложенные ответы.

Проверяется:
* ``proposed_answers`` у каждого вопроса (options/recommendation, «да/нет»,
  разметка в тексте, «На ваше усмотрение, действуйте»);
* согласие по шагу (``step_agree``/comment/move) сразу закрывает шаг:
  ``needs_you=false``, не входит в ``needs_you_count``, виден в
  ``consent_items`` («Принято, передано руководителю»), «Вернуть» отменяет;
* срок ожидания реакции ``REACTION_WAIT_S * CONSENT_RETURN_FACTOR``: шаг
  возвращается с пометкой «руководитель не ответил»;
* привратник одобрений: автоподтверждение ранее выданного (в задаче и в
  истории комнаты), дубли со ссылкой, непонятное не показывается, сомнительное
  остаётся с одной строкой, закрытие по тексту владельца;
* счётчик ``needs_you_count.total`` равен числу пунктов блока (равенство).
"""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.answers as answers_mod          # noqa: E402
import server.approval_gate as agate          # noqa: E402
import server.question_gate as gate           # noqa: E402
import server.registry as registry            # noqa: E402
import server.stale as stale_mod              # noqa: E402
from tests.helpers import Sandbox, SimAgents  # noqa: E402
from tests.test_answers import CliShim, _Base, _record  # noqa: E402   noqa: F401

ROOM = "cafe"
LEAD = "team-director"
STEP_TEXT = "Слить ветку auth в основную и прогнать тесты"
STEP_WHY = "От этого зависит общая сборка проекта."
STEP_CONS = "Согласиться — ветка вольётся в основную и тесты прогонятся; если нет — руководитель пересмотрит план."
STEP_OTHER = "Проверить состав и аллергены на этикетке по СанПиН до первой партии"
DECISION_TEXT = "Ставим кофемашину у входа в зал"
DECISION_WHY = "Рядом со входом."
DECISION_CONS = "Согласиться — кофемашину поставим у входа; если нет — останется на складе."
QUESTION_OPT = "Доставка на старте: только самовывоз или сразу курьер по городу?"
QUESTION_YES = "Подтверждаете запуск сборки на сервере?"
GOOD_WHY = "От этого зависит цена доставки в прайсе."


class _FakeCfg:
    def __init__(self, base: Path):
        self.state_dir = base / "state"
        self.data_dir = base / "data"
        self.hermes_home = base / "hermes"
        self.sandbox = True


class _PureBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agate-")
        self.cfg = _FakeCfg(Path(self.tmp))
        self.room = {"id": ROOM, "orchestrator": LEAD, "members": [], "critic": ""}


class ProposedAnswersTests(_PureBase):
    def test_options_and_recommendation_give_clickable_answers(self):
        question = {
            "text": QUESTION_OPT, "why": GOOD_WHY,
            "options": [
                {"id": "o1", "label": "Курьер по городу", "recommended": True,
                 "consequence": "Быстрее, но дороже"},
                {"id": "o2", "label": "Самовывоз", "consequence": "Дешевле"},
            ],
            "recommendation": "Курьер по городу",
        }
        rows = agate.proposed_answers(question)
        texts = [r["text"] for r in rows]
        self.assertIn("Курьер по городу", texts)
        self.assertIn("Самовывоз", texts)
        self.assertIn(agate.DISCRETION_TEXT, texts)
        rec = next(r for r in rows if r["text"] == "Курьер по городу")
        self.assertTrue(rec["recommended"])
        self.assertEqual(rec["option_id"], "o1")
        self.assertEqual(rows[-1]["kind"], "discretion")
        self.assertEqual(rows[-1]["text"], "На ваше усмотрение, действуйте")

    def test_yes_no_question_gets_yes_no_and_discretion(self):
        rows = agate.proposed_answers({"text": QUESTION_YES, "why": GOOD_WHY})
        texts = [r["text"] for r in rows]
        self.assertEqual(texts[:2], ["Да", "Нет"])
        self.assertTrue(rows[0]["recommended"])
        self.assertFalse(rows[1]["recommended"])
        self.assertEqual(rows[-1]["text"], agate.DISCRETION_TEXT)
        neg = agate.proposed_answers({"text": "Не удалять ли временные файлы?", "why": GOOD_WHY})
        self.assertEqual(neg[0]["text"], "Да")
        self.assertTrue(neg[1]["recommended"], "вопрос про отмену — рекомендуем «Нет»")

    def test_options_marked_in_text_are_parsed(self):
        text = ("Где открываем точку? А) В центре — дороже, но поток. "
                "Б) У дома — дешевле, тише (рекомендуется).")
        rows = agate.proposed_answers({"text": text, "why": GOOD_WHY})
        labels = [r["text"] for r in rows]
        self.assertTrue(any("В центре" in x for x in labels), labels)
        rec = next(r for r in rows if "У дома" in r["text"])
        self.assertTrue(rec["recommended"])
        self.assertEqual(rows[-1]["kind"], "discretion")

    def test_recommendation_without_options_becomes_answer(self):
        rows = agate.proposed_answers({"text": QUESTION_OPT, "why": GOOD_WHY,
                                       "recommendation": "Курьер по городу"})
        self.assertTrue(rows[0]["recommended"])
        self.assertEqual(rows[0]["text"], "Курьер по городу")
        self.assertIn(agate.DISCRETION_TEXT, [r["text"] for r in rows])

    def test_always_discretion_even_for_open_question(self):
        rows = agate.proposed_answers({"text": "Что делаем с вывеской?", "why": GOOD_WHY})
        self.assertTrue(rows)
        self.assertEqual(rows[-1]["text"], agate.DISCRETION_TEXT)


class GatePureTests(_PureBase):
    def _detail(self, **over):
        detail = {"id": "t_ap000001", "next_steps": [], "decisions": [], "approvals": [],
                  "open_questions": [], "thread": [], "tree": [], "status": "running",
                  "title": "Меню кофейни", "accepted": False, "archived": False}
        detail.update(over)
        return detail

    def _rec(self, **over):
        rec = {"root_id": "t_ap000001", "answers": {}, "step_actions": {},
               "consents": [], "steps_log": []}
        rec.update(over)
        return rec

    def test_previously_agreed_step_is_auto_confirmed_and_not_counted(self):
        rec = self._rec(consents=[{"kind": "step", "id": "ns_1", "text": STEP_TEXT,
                                   "at": 1797000000}])
        detail = self._detail(next_steps=[{"id": "ns_2", "text": STEP_TEXT, "state": "open",
                                           "why": STEP_WHY, "consequence": STEP_CONS}])
        agate.apply_gate(self.cfg, self.room, "t_ap000001", detail, rec)
        step = detail["next_steps"][0]
        self.assertTrue(step["auto_confirmed"])
        self.assertEqual(step["state"], "done")
        self.assertFalse(step["needs_you"])
        self.assertIn("подтверждено автоматически: вы уже согласились", step["auto_confirm_text"])
        self.assertEqual(detail["approval_gate"]["auto_confirmed"][0]["id"], "ns_2")
        stale_mod.decorate(detail)
        self.assertEqual(detail["needs_you_count"]["steps"], 0)
        self.assertEqual(detail["needs_you_count"]["total"], 0)
        self.assertEqual(detail["consent_items"][0]["kind"], "step")
        self.assertTrue(detail["consent_items"][0]["auto"])
        self.assertIn("подтверждено автоматически", detail["consent_items"][0]["label"])
        # «Вернуть»: отметка не даёт подтвердить снова
        agate.mark_undo(self.cfg, self.room, "t_ap000001", "step", "ns_2")
        detail2 = self._detail(next_steps=[{"id": "ns_2", "text": STEP_TEXT, "state": "open",
                                            "why": STEP_WHY, "consequence": STEP_CONS}])
        agate.apply_gate(self.cfg, self.room, "t_ap000001", detail2, rec)
        step2 = detail2["next_steps"][0]
        self.assertFalse(step2.get("auto_confirmed"))
        self.assertFalse(step2.get("gate_duplicate"))
        stale_mod.decorate(detail2)
        self.assertTrue(step2["needs_you"])
        self.assertEqual(detail2["needs_you_count"]["steps"], 1)

    def test_duplicate_steps_collapse_with_link_to_primary(self):
        detail = self._detail(next_steps=[
            {"id": "ns_1", "text": STEP_TEXT, "state": "open", "why": STEP_WHY,
             "consequence": STEP_CONS},
            {"id": "ns_2", "text": "Слить ветку auth в основную и прогнать тесты ещё раз",
             "state": "open", "why": STEP_WHY, "consequence": STEP_CONS},
        ])
        agate.apply_gate(self.cfg, self.room, "t_ap000001", detail, self._rec())
        first, second = detail["next_steps"]
        self.assertFalse(first.get("gate_duplicate"))
        self.assertTrue(second.get("gate_duplicate"))
        self.assertEqual(second["duplicate_of"], "ns_1")
        self.assertIn("То же, что основной пункт", second["duplicate_link"])
        self.assertEqual(first["linked_duplicates"][0]["id"], "ns_2")
        stale_mod.decorate(detail)
        self.assertEqual(detail["needs_you_count"]["steps"], 1)
        self.assertEqual(detail["needs_you_count"]["total"], 1)

    def test_unclear_step_is_not_shown_and_returned(self):
        detail = self._detail(next_steps=[{"id": "ns_1", "text": "Как в п. 3", "state": "open"}])
        agate.apply_gate(self.cfg, self.room, "t_ap000001", detail, self._rec())
        step = detail["next_steps"][0]
        self.assertTrue(step["gate_unclear"])
        self.assertFalse(step["needs_you"])
        self.assertIn("Пункт непонятен", step["gate_note"])
        self.assertEqual(detail["approvals_returned"][0]["id"], "ns_1")
        stale_mod.decorate(detail)
        self.assertEqual(detail["needs_you_count"]["total"], 0)

    def test_low_confidence_match_stays_open_with_one_line(self):
        # Порог уверенности поднят: совпадение ниже него, но выше «подсказки».
        gate.set_settings(self.cfg, ROOM, threshold=0.10, confident_threshold=1.01,
                          suggest_threshold=0.05)
        rec = self._rec(consents=[{"kind": "step", "id": "ns_1",
                                   "text": "Что делать с лимитом модели тестера (3.2-a, HTTP 402)?",
                                   "at": 1797000000}])
        detail = self._detail(next_steps=[{
            "id": "ns_2",
            "text": "Что делать с тестером: лимит модели останавливает 60 из 61 запуска",
            "state": "open", "why": STEP_WHY, "consequence": STEP_CONS}])
        agate.apply_gate(self.cfg, self.room, "t_ap000001", detail, rec)
        step = detail["next_steps"][0]
        self.assertFalse(step.get("auto_confirmed"))
        self.assertTrue(step.get("gate_suspect"), step)
        self.assertIn("Похоже, вы уже согласовали это", step["gate_suspect"]["line"])
        self.assertIn("согласуйте ещё раз", step["gate_suspect"]["line"])
        stale_mod.decorate(detail)
        self.assertTrue(step["needs_you"])
        self.assertEqual(detail["needs_you_count"]["steps"], 1)

    def test_owner_message_with_explicit_yes_closes_step(self):
        detail = self._detail(
            thread=[{"id": "m_1", "author_kind": "mikhail", "at": 1797000500,
                     "text": "Согласен: слить ветку auth в основную и прогнать тесты."}],
            next_steps=[{"id": "ns_1", "text": STEP_TEXT, "state": "open",
                         "why": STEP_WHY, "consequence": STEP_CONS}])
        agate.apply_gate(self.cfg, self.room, "t_ap000001", detail, self._rec())
        step = detail["next_steps"][0]
        self.assertTrue(step.get("auto_closed_by"))
        self.assertEqual(step["auto_closed_by"]["message_id"], "m_1")
        self.assertEqual(step["state"], "done")
        self.assertFalse(step["needs_you"])
        self.assertIn("закрыто вашим сообщением", step["auto_close_text"])
        stale_mod.decorate(detail)
        self.assertEqual(detail["needs_you_count"]["total"], 0)
        self.assertIn("закрыто вашим сообщением", detail["consent_items"][0]["label"])

    def test_owner_message_without_explicit_yes_does_not_close(self):
        detail = self._detail(
            thread=[{"id": "m_1", "author_kind": "mikhail", "at": 1797000500,
                     "text": "Подумаем про ветку auth и тесты позже."}],
            next_steps=[{"id": "ns_1", "text": STEP_TEXT, "state": "open",
                         "why": STEP_WHY, "consequence": STEP_CONS}])
        agate.apply_gate(self.cfg, self.room, "t_ap000001", detail, self._rec())
        step = detail["next_steps"][0]
        self.assertFalse(step.get("auto_closed_by"))
        stale_mod.decorate(detail)
        self.assertTrue(step["needs_you"])

    def test_decision_auto_confirmed_and_approval_auto_confirmed(self):
        rec = self._rec(consents=[
            {"kind": "decision", "id": "d_1", "text": DECISION_TEXT, "at": 1797000100},
            {"kind": "approval", "id": "ap_0", "text": "Запуск скрипта сборки",
             "key": "script execution via heredoc", "at": 1797000200},
        ])
        detail = self._detail(
            decisions=[{"id": "d_2", "text": DECISION_TEXT, "why": DECISION_WHY,
                        "consequence": DECISION_CONS,
                        "status": "proposed", "open": True}],
            approvals=[{"id": "ap_1", "state": "pending", "actionable": True,
                        "description": "Запуск скрипта сборки", "command": "python build.py",
                        "pattern_key": "script execution via heredoc",
                        "actions": [{"id": "once"}, {"id": "always"}]}])
        agate.apply_gate(self.cfg, self.room, "t_ap000001", detail, rec)
        decision = detail["decisions"][0]
        approval = detail["approvals"][0]
        self.assertTrue(decision["auto_confirmed"])
        self.assertEqual(decision["status"], "accepted")
        self.assertFalse(decision["needs_you"])
        self.assertTrue(approval["auto_confirmed"])
        self.assertEqual(approval["state"], "granted_always")
        self.assertFalse(approval["needs_you"])
        stale_mod.decorate(detail)
        self.assertEqual(detail["needs_you_count"]["total"], 0)
        kinds = sorted(x["kind"] for x in detail["consent_items"])
        self.assertEqual(kinds, ["approval", "decision"])


class ApprovalsApiTests(_Base):
    """Сквозь настоящие маршруты: согласие, «Вернуть», автоподтверждение, дубли."""

    def setUp(self):
        super().setUp()
        # История комнаты общая на песочницу класса: чистим согласия/ответы
        # прошлых тестов, чтобы автоподтверждение не срабатывало через тесты.
        try:
            for rec in registry.list_requests(self.cfg, ROOM, limit=None) or []:
                root_id = str(rec.get("root_id") or "")
                if root_id:
                    registry.update(self.cfg, ROOM, root_id,
                                    {"consents": [], "answers": {}, "step_actions": {},
                                     "steps_log": []})
        except Exception:
            pass
        try:
            gate.state_path(self.cfg, ROOM).unlink()
        except OSError:
            pass

    def _request(self, steps=None, decisions=None, questions=None):
        root = self.sa.card("Собери план стирки для прачечной", LEAD, status="running")
        metadata = {"next_steps": steps if steps is not None else [
            {"text": STEP_TEXT, "owner": "default", "why": STEP_WHY, "consequence": STEP_CONS},
        ], "decisions": decisions or [], "open_questions": questions or [],
            "stage": {"current": "start",
                      "phases": [{"id": "start", "title": "Старт",
                                  "status": "active", "note": ""}]}}
        self.sa.finish(root, "План собран, нужно ваше слово.", metadata)
        registry.add_request(self.cfg, ROOM, _record(root, title="Прачечная на районе",
                                                     text="Собери план стирки"))
        return root

    def _step(self, detail):
        return next(s for s in detail.get("next_steps") or [] if s.get("id"))

    def test_step_agree_closes_step_counter_and_restores(self):
        rid = self._request()
        detail = self.detail(rid)
        step = self._step(detail)
        self.assertEqual(detail["needs_you_count"]["steps"], 1)
        self.assertEqual(detail["needs_you_count"]["total"], 1)
        status, payload, _ = self.actions(rid, action="step_agree", step_id=step["id"])
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["step"]["state"], "answered")
        detail2 = self.detail(rid)
        closed = self._step(detail2)
        self.assertEqual(closed["state"], "answered")
        self.assertFalse(closed["needs_you"])
        self.assertEqual(detail2["needs_you_count"]["steps"], 0)
        self.assertEqual(detail2["needs_you_count"]["total"], 0)
        self.assertEqual(detail2["consent_count"], 1)
        item = detail2["consent_items"][0]
        self.assertEqual(item["kind"], "step")
        self.assertEqual(item["label"], "Принято, передано руководителю")
        self.assertTrue(item["time_text"])
        self.assertIn("Вернуть", [a["label"] for a in closed["actions"]])
        # «Вернуть» — снова ждёт и снова в счётчике
        status, undone, _ = self.actions(rid, action="consent_undo",
                                         target={"kind": "step", "id": step["id"]})
        self.assertEqual(status, 200, undone)
        self.assertTrue(undone.get("restored"))
        detail3 = self.detail(rid)
        back = self._step(detail3)
        self.assertEqual(back["state"], "open")
        self.assertTrue(back["needs_you"])
        self.assertEqual(detail3["needs_you_count"]["steps"], 1)
        self.assertEqual(detail3["needs_you_count"]["total"], 1)
        self.assertEqual(detail3["consent_count"], 0)

    def test_comment_move_drop_also_close_step(self):
        for action, extra in (
            ("step_comment", {"text": "Уточнить срок до пятницы"}),
            ("step_move", {"due": "2026-12-30"}),
        ):
            rid = self._request()
            step = self._step(self.detail(rid))
            status, payload, _ = self.actions(rid, action=action, step_id=step["id"], **extra)
            self.assertEqual(status, 200, payload)
            detail = self.detail(rid)
            self.assertEqual(self._step(detail)["state"], "answered", action)
            self.assertEqual(detail["needs_you_count"]["steps"], 0, action)
            self.assertEqual(detail["consent_count"], 1, action)
        rid = self._request()
        step = self._step(self.detail(rid))
        status, payload, _ = self.actions(rid, action="step_drop", step_id=step["id"])
        self.assertEqual(status, 200, payload)
        detail = self.detail(rid)
        self.assertEqual(self._step(detail)["state"], "dismissed")
        self.assertEqual(detail["needs_you_count"]["steps"], 0)
        self.assertEqual(detail["consent_count"], 0, "drop закрывает, а не «передано»")

    def test_overdue_consent_returns_with_no_reply_note(self):
        step = {"id": "ns_1", "text": STEP_TEXT, "state": "open"}
        action = {"kind": "agree", "at": 1_000_000}
        old_now = 1_000_000 + answers_mod.CONSENT_WAIT_S + 5
        view = answers_mod.apply_step(dict(step), action, None, now=old_now)
        self.assertEqual(view["state"], "open")
        self.assertTrue(view["returned_no_reply"])
        self.assertEqual(view["no_reply_note"], "руководитель не ответил")
        self.assertEqual(view["reaction_label"], "руководитель не ответил")
        fresh_now = 1_000_000 + 30
        view2 = answers_mod.apply_step(dict(step), action, None, now=fresh_now)
        self.assertEqual(view2["state"], "answered")
        self.assertFalse(view2["returned_no_reply"])
        self.assertGreaterEqual(answers_mod.CONSENT_WAIT_S,
                                answers_mod.REACTION_WAIT_S * 2)

    def test_auto_confirm_same_step_in_same_request_via_history(self):
        rid = self._request(steps=[{"text": STEP_TEXT, "owner": "default", "why": STEP_WHY,
                                    "consequence": STEP_CONS}])
        step = self._step(self.detail(rid))
        self.actions(rid, action="step_agree", step_id=step["id"])
        # повторный запрос в комнате с тем же шагом — автоподтверждение
        rid2 = self._request(steps=[{"text": STEP_TEXT, "owner": "default", "why": STEP_WHY,
                                     "consequence": STEP_CONS}])
        detail = self.detail(rid2)
        step2 = self._step(detail)
        self.assertTrue(step2.get("auto_confirmed"), step2)
        self.assertEqual(step2["state"], "done")
        self.assertIn("подтверждено автоматически: вы уже согласились",
                      step2["auto_confirm_text"])
        self.assertFalse(step2["needs_you"])
        self.assertEqual(detail["needs_you_count"]["total"], 0)
        self.assertEqual(detail["consent_count"], 1)
        self.assertTrue(detail["consent_items"][0]["auto"])
        self.assertIn("подтверждено автоматически", detail["consent_items"][0]["label"])
        # «Вернуть»: шаг снова в списке и счётчике, второй раз не подтверждается
        status, undone, _ = self.actions(rid2, action="consent_undo",
                                         target={"kind": "step", "id": step2["id"]})
        self.assertEqual(status, 200, undone)
        detail2 = self.detail(rid2)
        back = self._step(detail2)
        self.assertFalse(back.get("auto_confirmed"))
        self.assertEqual(back["state"], "open")
        self.assertTrue(back["needs_you"])
        self.assertEqual(detail2["needs_you_count"]["steps"], 1)
        self.assertEqual(detail2["needs_you_count"]["total"], 1)
        self.assertEqual(detail2["consent_count"], 0)
        # повторное чтение не подтверждает снова
        detail3 = self.detail(rid2)
        self.assertFalse(self._step(detail3).get("auto_confirmed"))

    def test_duplicate_steps_collapse_in_detail(self):
        rid = self._request(steps=[
            {"text": STEP_TEXT, "owner": "default", "why": STEP_WHY, "consequence": STEP_CONS},
            {"text": "Слить ветку auth в основную и прогнать тесты ещё раз", "owner": "default",
             "why": STEP_WHY, "consequence": STEP_CONS},
        ])
        detail = self.detail(rid)
        steps = [s for s in detail["next_steps"] if s.get("id")]
        self.assertEqual(len(steps), 2)
        primary = steps[0]
        dup = next(s for s in steps if s.get("gate_duplicate"))
        self.assertEqual(dup["duplicate_of"], primary["id"])
        self.assertEqual(detail["needs_you_count"]["steps"], 1)
        self.assertEqual(detail["needs_you_count"]["total"], 1)
        self.assertEqual(primary["linked_duplicates"][0]["id"], dup["id"])

    def test_unclear_step_is_hidden_from_counter(self):
        rid = self._request(steps=[{"text": "Как в п. 3", "owner": "default"}])
        detail = self.detail(rid)
        step = self._step(detail)
        self.assertTrue(step["gate_unclear"])
        self.assertFalse(step["needs_you"])
        self.assertEqual(detail["needs_you_count"]["steps"], 0)
        self.assertEqual(detail["needs_you_count"]["total"], 0)
        self.assertEqual(len(detail["approvals_returned"]), 1)

    def test_decision_accept_closes_and_restores(self):
        rid = self._request(steps=[], decisions=[{"text": DECISION_TEXT, "why": DECISION_WHY,
                                                  "consequence": DECISION_CONS,
                                                  "status": "proposed"}])
        detail = self.detail(rid)
        decision = detail["decisions"][0]
        self.assertEqual(detail["needs_you_count"]["decisions"], 1)
        status, payload, _ = self.actions(rid, action="decision", decision_id=decision["id"],
                                          decision="accept")
        self.assertEqual(status, 200, payload)
        detail2 = self.detail(rid)
        closed = detail2["decisions"][0]
        self.assertEqual(closed["status"], "accepted")
        self.assertFalse(closed["needs_you"])
        self.assertEqual(detail2["needs_you_count"]["decisions"], 0)
        self.assertEqual(detail2["needs_you_count"]["total"], 0)
        self.assertEqual(detail2["consent_count"], 1)
        self.assertEqual(detail2["consent_items"][0]["kind"], "decision")
        self.assertEqual(detail2["consent_items"][0]["label"], "Принято, передано руководителю")
        status, undone, _ = self.actions(rid, action="consent_undo",
                                         target={"kind": "decision", "id": decision["id"]})
        self.assertEqual(status, 200, undone)
        detail3 = self.detail(rid)
        self.assertEqual(detail3["decisions"][0]["status"], "proposed")
        self.assertEqual(detail3["needs_you_count"]["decisions"], 1)

    def test_questions_have_proposed_answers_and_click_sends_standard_answer(self):
        rid = self._request(steps=[], questions=[
            {"text": QUESTION_OPT, "why": GOOD_WHY, "blocking": True,
             "options": [{"id": "o1", "label": "Курьер по городу", "recommended": True},
                         {"id": "o2", "label": "Самовывоз"}],
             "recommendation": "Курьер по городу"},
            {"text": QUESTION_YES, "why": GOOD_WHY},
        ])
        detail = self.detail(rid)
        opened = detail["questions_open"]
        self.assertEqual(len(opened), 2)
        for row in opened:
            self.assertIsInstance(row.get("proposed_answers"), list)
            self.assertTrue(row["proposed_answers"], row)
            self.assertTrue(any(a.get("kind") == "discretion" for a in row["proposed_answers"]))
        first = next(q for q in opened if q["text"] == QUESTION_OPT)
        rec = next(a for a in first["proposed_answers"] if a["text"] == "Курьер по городу")
        self.assertTrue(rec["recommended"])
        self.assertEqual(rec["option_id"], "o1")
        yes = next(q for q in opened if q["text"] == QUESTION_YES)
        self.assertEqual([a["text"] for a in yes["proposed_answers"][:2]], ["Да", "Нет"])
        # клик по рекомендуемому варианту — штатный ответ (answer_option)
        status, payload, _ = self.actions(rid, action="answer_option",
                                          question_id=first["id"], option_id="o1")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["answer"]["state"], "sent")
        stored = registry.get(self.cfg, ROOM, rid)["answers"][first["id"]]
        self.assertIn("Курьер по городу", stored["text"])
        # «На ваше усмотрение» — штатный ответ текстом
        status, payload2, _ = self.actions(rid, action="answer_custom",
                                           question_id=yes["id"],
                                           text="на усмотрение руководителя")
        self.assertEqual(status, 200, payload2)
        self.assertEqual(payload2["answer"]["state"], "sent")
        stored2 = registry.get(self.cfg, ROOM, rid)["answers"][yes["id"]]
        self.assertEqual(stored2["text"], "на усмотрение руководителя")

    def test_owner_message_closes_step_by_owner_text(self):
        rid = self._request()
        # сообщение владельца в ленте с явным согласием по теме шага
        self.sa.comment(rid, "mikhail",
                        "Согласен: слить ветку auth в основную и прогнать тесты.")
        detail = self.detail(rid)
        step = self._step(detail)
        self.assertTrue(step.get("auto_closed_by"), step)
        self.assertEqual(step["state"], "done")
        self.assertEqual(detail["needs_you_count"]["steps"], 0)
        self.assertEqual(detail["needs_you_count"]["total"], 0)
        self.assertIn("закрыто вашим сообщением", detail["consent_items"][0]["label"])

    def test_contract_and_duty_templates_ask_agent_for_options(self):
        import server.contract as contract_mod
        import server.duty_templates as duty_mod
        from server import contract_w34_questions as w34
        text = contract_mod.CONTRACT_FULL if hasattr(contract_mod, "CONTRACT_FULL") else ""
        self.assertIn("кнопки", w34.SECTION_TEXT)
        self.assertIn("предложенные ответы", w34.SECTION_TEXT)
        self.assertIn("Варианты и рекомендацию", duty_mod.QUESTION_FORMAT_HINT)
        self.assertIn("question_format", duty_mod.list_templates())


if __name__ == "__main__":
    unittest.main()
