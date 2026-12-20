# -*- coding: utf-8 -*-
"""Волна 39, 1.17.0 — шкала важности и доверия руководителю.

Проверяется детерминированно, без LLM и без записи в реальные профили Hermes:
* классификатор важности: рутина/среднее/важное/необратимое, правило и «почему»;
* шкала доверия 0…4 (по умолчанию 2) и переопределение на задачу;
* автоматические решения руководителя на каждом уровне; critical ВСЕГДА у владельца;
* вопрос без рекомендации не принимается автоматически → очередь «Решить за владельца»;
* «Изменить» (leader_undo) возвращает пункт владельцу со статусом «пересмотреть»;
* счётчик needs_you_count — только владельцу, «решил руководитель» — отдельно;
* журнал в timeline и journal.jsonl; в видимом тексте нет сырых id.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.answers as answers_mod          # noqa: E402
import server.approval_gate as agate          # noqa: E402
import server.autorun_policy as policy        # noqa: E402
import server.duty_templates as duty          # noqa: E402
import server.engine_write as ew              # noqa: E402
import server.importance as imp               # noqa: E402
import server.rooms as rooms_mod              # noqa: E402
import server.stale as stale_mod              # noqa: E402

ROOM = {"id": "cafe", "orchestrator": "lead", "decision_trust": 2}


class _Cfg:
    def __init__(self, base: Path):
        self.state_dir = base / "state"
        self.data_dir = base / "data"
        self.hermes_home = base / "hermes"
        self.sandbox = True


class ClassifyTests(unittest.TestCase):
    def test_routine_examples(self):
        cases = [
            "Влить PR/merge, после зелёного CI проверить main",
            "После пункта нарезать карточки",
            "Создать карточки по плану",
            "Запустить проверки и тесты",
            "Прогнать тесты перед сдачей",
            "Поменять порядок шагов в плане",
            "Переименовать файл отчёта",
            "Пуш в приватный репозиторий после проверки секретов",
        ]
        for text in cases:
            with self.subTest(text=text):
                info = imp.classify("step", {"text": text})
                self.assertEqual(info["level"], "routine", info)
                self.assertTrue(info["rule_id"].startswith("routine_"))
                self.assertIn("правило", info["why"])
                self.assertEqual(info["label"], "простое")

    def test_medium_examples(self):
        for text in ["Поправить ТЗ без смены цели",
                     "Выбрать архитектуру хранения заказов",
                     "Правка ТЗ: уточнить формулировку"]:
            info = imp.classify("decision", {"text": text})
            self.assertEqual(info["level"], "medium", info)
            self.assertEqual(info["label"], "среднее")

    def test_important_examples(self):
        for text in ["Сменить бизнес-цель и объём работ",
                     "Потратить бюджет на рекламу",
                     "Подготовить рассылку внешним контактам",
                     "Согласовать договор и налоговый режим"]:
            info = imp.classify("decision", {"text": text})
            self.assertEqual(info["level"], "important", info)
            self.assertEqual(info["label"], "важное")

    def test_critical_examples(self):
        cases = [
            "Удалить ветку feature и worktree",
            "Сделать force-push в main",
            "Опубликовать релиз наружу",
            "Изменить секреты и токены доступа",
            "Оплатить подписку на сервис",
            "Отправить письмо клиенту",
            "Изменить config.yaml профиля Hermes",
        ]
        for text in cases:
            with self.subTest(text=text):
                info = imp.classify("step", {"text": text})
                self.assertEqual(info["level"], "critical", info)
                self.assertEqual(info["label"], "необратимое")
                self.assertTrue(info["rule_id"].startswith("critical_"), info)

    def test_unknown_raises_to_medium(self):
        info = imp.classify("decision", {"text": "Обсудим вариант оформления зала"})
        self.assertEqual(info["level"], "medium")
        self.assertTrue(info["why"])

    def test_question_without_recommendation_is_medium_and_not_deterministic(self):
        q = {"text": "Какой вариант доставки выбрать?",
             "options": [{"id": "o1", "label": "Курьер"},
                         {"id": "o2", "label": "Самовывоз"}]}
        info = imp.classify("question", q)
        self.assertEqual(info["level"], "medium")
        self.assertEqual(info["rule_id"], "medium_choice_no_rec")
        self.assertIsNone(imp.deterministic_decision("question", q))

    def test_question_with_recommendation_is_routine_and_deterministic(self):
        q = {"text": "Подтверждаете запуск сборки?",
             "recommendation": "Да",
             "proposed_answers": [{"id": "p1", "text": "Да", "recommended": True},
                                  {"id": "p2", "text": "Нет", "recommended": False}]}
        info = imp.classify("question", q)
        self.assertEqual(info["level"], "routine")
        decision = imp.deterministic_decision("question", q)
        self.assertIsNotNone(decision)
        self.assertEqual(decision["answer_text"], "Да")

    def test_rules_are_data_with_why(self):
        self.assertTrue(imp.RULES)
        for rule in imp.RULES:
            self.assertIn(rule["level"], imp.LEVELS)
            self.assertTrue(rule["id"])
            self.assertTrue(rule["title"])

    def test_trust_scale_floor(self):
        self.assertEqual(imp.DEFAULT_TRUST, 2)
        self.assertEqual(imp.TRUST_LABELS[0], "Всё решаю я")
        self.assertEqual(imp.TRUST_LABELS[4], "Всё, кроме необратимого")
        self.assertEqual(imp.allowed_rank(0), -1)
        self.assertEqual(imp.allowed_rank(1), 0)
        self.assertEqual(imp.allowed_rank(2), 1)
        self.assertEqual(imp.allowed_rank(4), 2)  # critical (rank 3) never allowed
        self.assertEqual(imp.SAFETY_FLOOR, "critical")
        for value in range(5):
            self.assertNotIn(3, [imp.rank(lvl) for lvl in imp.LEVELS
                                 if imp.rank(lvl) <= imp.allowed_rank(value)])

    def test_room_normalizes_trust_setting(self):
        self.assertEqual(rooms_mod._norm_decision_trust(None), 2)
        self.assertEqual(rooms_mod._norm_decision_trust(4), 4)
        self.assertEqual(rooms_mod._norm_decision_trust(9), 2)
        self.assertEqual(rooms_mod._check_decision_trust(0), 0)
        with self.assertRaises(rooms_mod.RoomsError):
            rooms_mod._check_decision_trust(5)
        with self.assertRaises(rooms_mod.RoomsError):
            rooms_mod._check_decision_trust("2")


def _detail():
    q_yes = {"id": "q_yes", "text": "Подтверждаете запуск сборки?", "why": "нужно",
             "recommendation": "Да", "needs_answer": True,
             "proposed_answers": [{"id": "p1", "text": "Да", "recommended": True},
                                  {"id": "p2", "text": "Нет", "recommended": False}]}
    q_open = {"id": "q_open", "text": "Какой вариант доставки выбрать?", "why": "нужно",
              "options": [{"id": "o1", "label": "Курьер"}, {"id": "o2", "label": "Самовывоз"}],
              "needs_answer": True}
    return {
        "id": "t_root", "title": "Задача café", "status": "working", "accepted": False,
        "archived": False, "thread": [], "timeline": [],
        "open_questions": [q_yes],
        "questions_open": [q_yes],
        "next_steps": [
            {"id": "ns_merge", "text": "Влить PR/merge после зелёного CI", "why": "сборка",
             "state": "open", "needs_you": True},
            {"id": "ns_del", "text": "Удалить ветку feature", "why": "уборка",
             "state": "open", "needs_you": True},
        ],
        "decisions": [
            {"id": "d_med", "text": "Поправить ТЗ без смены цели", "why": "уточнение",
             "status": "proposed", "open": True},
            {"id": "d_imp", "text": "Сменить бизнес-цель и объём работ", "why": "рынок",
             "status": "proposed", "open": True},
        ],
        "approvals": [], "tree": [], "blocked_waiting": [], "questions_summary": {},
    }


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="w39-imp-"))
        self.cfg = _Cfg(self.tmp)

    def _run(self, level, detail=None, rec=None):
        room = dict(ROOM, decision_trust=level)
        detail = detail if detail is not None else _detail()
        rec = rec if rec is not None else {"root_id": "t_root"}
        summary = imp.apply_policy(self.cfg, room, "t_root", detail, rec, now=1797000000)
        stale_mod.decorate(detail)
        imp.finalize(detail)
        return detail, summary

    def test_levels_0_to_4_and_critical_always_owner(self):
        # (уровень → сколько решает руководитель; critical всегда у владельца)
        expected = {0: 0, 1: 2, 2: 3, 3: 3, 4: 4}
        for level, count in expected.items():
            with self.subTest(level=level):
                # своё состояние на каждый уровень
                sub = Path(tempfile.mkdtemp(prefix="w39-l%d-" % level))
                self.cfg = _Cfg(sub)
                detail, summary = self._run(level)
                auto_steps = [s for s in detail["next_steps"] if s.get("leader_auto")]
                auto_decs = [d for d in detail["decisions"] if d.get("leader_auto")]
                self.assertEqual(len(auto_steps) + len(auto_decs) + (
                    1 if detail["questions_open"] == [] and detail["open_questions"] == [] else 0),
                    count, summary)
                self.assertEqual(detail["leader_decided_count"], count)
                # необратимое — никогда не решается автоматически
                del_step = next(s for s in detail["next_steps"] if s["id"] == "ns_del")
                self.assertFalse(del_step.get("leader_auto"))
                self.assertTrue(del_step.get("needs_you"))
                self.assertEqual(del_step["importance"]["level"], "critical")
                self.assertEqual(detail["leader_decided_count"], count)
                self.assertEqual(detail["needs_you_count"]["total"], 5 - count)
                self.assertEqual(summary["owner"], 5 - count)
                # «решил руководитель» не попадает в согласия владельца
                self.assertEqual(detail["consent_count"], 0)
                # журнал в хронологии задачи и в journal.jsonl
                self.assertEqual(len(detail["timeline"]), count)
                self.assertTrue(all(e["kind"] == "leader_auto" for e in detail["timeline"]))
                room_dir = self.cfg.state_dir / "cafe"
                lines = []
                if (room_dir / "journal.jsonl").is_file():
                    lines = [json_line for json_line in
                             (room_dir / "journal.jsonl").read_text(encoding="utf-8").splitlines()
                             if json_line.strip()]
                self.assertEqual(len(lines), count)

    def test_level_4_allows_important_but_not_critical(self):
        detail, _ = self._run(4)
        d_imp = next(d for d in detail["decisions"] if d["id"] == "d_imp")
        self.assertTrue(d_imp.get("leader_auto"))
        self.assertEqual(d_imp["status"], "accepted")
        self.assertFalse(d_imp.get("needs_you"))
        self.assertEqual(detail["needs_you_count"]["total"], 1)
        self.assertEqual(detail["needs_you_count"]["steps"], 1)

    def test_level_0_owner_decides_everything(self):
        detail, _ = self._run(0)
        self.assertEqual(detail["leader_decided_count"], 0)
        self.assertEqual(detail["needs_you_count"]["total"], 5)
        for step in detail["next_steps"]:
            self.assertTrue(step.get("needs_you"))
            self.assertIn("importance", step)
        self.assertTrue(all(q.get("importance") for q in detail["questions_open"]))

    def test_task_override_beats_room(self):
        detail, summary = self._run(2, rec={"root_id": "t_root", "decision_trust": 0})
        self.assertEqual(summary["effective_level"], 0)
        self.assertEqual(detail["leader_decided_count"], 0)
        self.assertEqual(detail["decision_trust"]["task"], 0)

    def test_routine_question_is_answered_by_recommendation(self):
        detail, _ = self._run(2)
        self.assertEqual(detail["questions_open"], [])
        self.assertEqual(detail["open_questions"], [])
        rec = detail["leader_decided_items"][0]
        self.assertEqual(rec["kind"], "question")
        self.assertEqual(rec["decision_text"], "Да")
        self.assertEqual(rec["actor"], "leader_auto")

    def test_question_without_recommendation_not_auto_answered_goes_to_queue(self):
        detail = _detail()
        q_open = {"id": "q_open", "text": "Какой вариант доставки выбрать?", "why": "нужно",
                  "options": [{"id": "o1", "label": "Курьер"}, {"id": "o2", "label": "Самовывоз"}],
                  "needs_answer": True}
        detail["open_questions"] = [q_open]
        detail["questions_open"] = [q_open]
        # только этот вопрос: остальные пункты уберём, чтобы считать точно
        detail["next_steps"] = []
        detail["decisions"] = []
        created = []

        def fake_create(title, body, idem):
            created.append((title, body, idem))
            return "t_leader_card"

        room = dict(ROOM, decision_trust=2)
        summary = imp.apply_policy(self.cfg, room, "t_root", detail, {"root_id": "t_root"},
                                   now=1797000000, card_creator=fake_create)
        stale_mod.decorate(detail)
        imp.finalize(detail)
        self.assertEqual(detail["leader_decided_count"], 0)
        self.assertEqual(detail["leader_queue_count"], 1)
        self.assertEqual(summary["leader_queue"], 1)
        self.assertEqual(detail["needs_you_count"]["total"], 0)
        self.assertEqual(detail["leader_auto_queue"]["card_id"], "t_leader_card")
        self.assertEqual(len(created), 1)
        self.assertTrue(created[0][0].startswith("Решить за владельца:"))
        self.assertIn("answer", created[0][1])
        self.assertIn("Курьер", created[0][1])
        # повторное чтение не плодит карточку
        detail2 = _detail()
        detail2["open_questions"] = [dict(q_open)]
        detail2["questions_open"] = [dict(q_open)]
        detail2["next_steps"] = []
        detail2["decisions"] = []
        imp.apply_policy(self.cfg, room, "t_root", detail2, {"root_id": "t_root"},
                         now=1797000100, card_creator=fake_create)
        self.assertEqual(len(created), 1)
        self.assertEqual(detail2["leader_queue_count"], 1)
        # вид политики зарегистрирован
        self.assertIn("leader_decision", policy.KINDS)
        self.assertIn("leader_decision", policy.KIND_RU)

    def test_question_without_recommendation_at_level_0_stays_with_owner(self):
        detail = _detail()
        q_open = {"id": "q_open", "text": "Какой вариант доставки выбрать?", "why": "нужно",
                  "options": [{"id": "o1", "label": "Курьер"}, {"id": "o2", "label": "Самовывоз"}],
                  "needs_answer": True}
        detail["open_questions"] = [q_open]
        detail["questions_open"] = [q_open]
        detail["next_steps"] = []
        detail["decisions"] = []
        detail, _ = self._run(0, detail)
        self.assertEqual(detail["leader_queue_count"], 0)
        self.assertEqual(detail["needs_you_count"]["questions"], 1)
        self.assertEqual(detail["questions_open"][0]["importance"]["level"], "medium")

    def test_undo_returns_item_to_owner_as_review(self):
        detail, _ = self._run(2)
        self.assertEqual(detail["leader_decided_count"], 3)
        result = imp.undo(self.cfg, ROOM, "t_root", "step", "ns_merge")
        self.assertTrue(result["restored"])
        self.assertEqual(result["review_state"], "пересмотреть")
        detail2 = _detail()
        room = dict(ROOM, decision_trust=2)
        imp.apply_policy(self.cfg, room, "t_root", detail2, {"root_id": "t_root"})
        stale_mod.decorate(detail2)
        imp.finalize(detail2)
        step = next(s for s in detail2["next_steps"] if s["id"] == "ns_merge")
        self.assertFalse(step.get("leader_auto"))
        self.assertTrue(step.get("needs_you"))
        self.assertEqual(step.get("review_state"), "пересмотреть")
        self.assertTrue(step.get("importance_undone"))
        self.assertEqual(detail2["leader_decided_count"], 2)
        self.assertTrue(any("Возвращено владельцу" in e["text"]
                            for e in detail2["timeline"]))

    def test_no_raw_ids_in_visible_text(self):
        detail = _detail()
        detail["next_steps"][0]["text"] = "Влить PR/merge по задаче t_abc123 и q_xyz (CI)"
        room = dict(ROOM, decision_trust=2)
        imp.apply_policy(self.cfg, room, "t_root", detail, {"root_id": "t_root"})
        rec = next(x for x in detail["leader_decided_items"] if x["id"] == "ns_merge")
        self.assertNotIn("t_abc123", rec["title"])
        self.assertNotIn("q_xyz", rec["title"])
        self.assertIn("пункт", rec["title"])
        self.assertNotIn("t_", rec["why"])

    def test_preview_counts_all_levels(self):
        detail = _detail()
        preview = imp.preview_detail(detail, 2)
        self.assertEqual(len(preview["levels"]), 5)
        by_level = {row["level"]: row for row in preview["levels"]}
        total = preview["total"]
        self.assertEqual(by_level[0]["owner"], total)
        self.assertEqual(by_level[0]["leader"] + by_level[0]["queue"], 0)
        # critical всегда у владельца
        for level in range(5):
            self.assertGreaterEqual(by_level[level]["owner"], 1)
        # на 4 всё, кроме необратимого, уходит руководителю (или в очередь)
        self.assertEqual(by_level[4]["owner"], 1)
        self.assertEqual(by_level[4]["leader"] + by_level[4]["queue"], total - 1)
        self.assertTrue(preview["criteria"])

    def test_instructions_warn_against_routine_questions(self):
        for text in (duty.APPROVAL_FORMAT_HINT, duty.QUESTION_FORMAT_HINT, ew.ROOT_LEADER_RULES):
            self.assertIn("рутин", text.lower())
        self.assertIn("не проси", duty.APPROVAL_FORMAT_HINT.lower())
        self.assertIn("не задавай", ew.ROOT_LEADER_RULES.lower())


if __name__ == "__main__":
    unittest.main()
