# -*- coding: utf-8 -*-
"""W36-P2 (K1, Д91): видимая реакция руководителя на сообщение человека.

Проверяется поведение, а не наличие поля:

* разбор комментария руководителя «Учтено в версии N …»: версия, итог (1–3
  предложения), вопросы из «Вслух: …», названные навыки/файлы;
* состояния: accounted / needs_you / reading / received / none — по доказательствам,
  без выдумывания;
* сообщение «не по теме» не получает чужую реакцию (q_/d_/sf_ называют id явно);
* ``attach`` раскладывает reaction по ленте и отдаёт ``last_reaction_at``.

    python -m unittest tests.test_w36_reaction -v

Данные вымышленные (кофейня/химчистка), модели не вызываются.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.reaction as reaction_mod       # noqa: E402


LEAD = "team-director"
RID = "t_1a2b3c4d"

LEADER_SVOD = (
    "[Руководитель · свод] Учтено в версии 30 (замечание sf_6). Файлы эксперта "
    "(ТЗ v18 и разбор) прочитал и принял как эталон. Записан навык tz-for-agent-team. "
    "Вслух: (1) задание для кодера не удалял — это решение за вами; "
    "(2) расхождение не снято: цена набора — 50 или 55 R$ (свод против реестра); "
    "(3) v18 в разработку не запускал — вы просили только учесть."
)


def _human(text: str, at: int = 1000, **extra) -> dict:
    item = {"id": "c%d" % at, "at": at, "author_kind": "mikhail", "author": "mikhail",
            "author_label": "Вы", "text": text, "task_id": RID, "kind": "message"}
    item.update(extra)
    return item


def _leader(text: str, at: int, task_id: str = RID, item_id: str = "c") -> dict:
    return {"id": item_id, "at": at, "author_kind": "agent", "author": LEAD,
            "author_label": "Глеб · руководитель комнаты", "text": text,
            "task_id": task_id, "kind": "comment"}


def _store(sf_text: str) -> dict:
    return {"rid": RID, "items": [{"id": "sf_6", "at": 995, "text": sf_text,
                                   "status": "answered", "answered_in": 30}]}


class ParseLeaderTextTest(unittest.TestCase):
    """Разбор комментария: только исходный текст, ничего не придумано."""

    def test_version_summary_questions_artifacts(self):
        parsed = reaction_mod.parse_leader_text(LEADER_SVOD)
        self.assertEqual(parsed["version"], 30)
        self.assertTrue(parsed["accounted"])
        self.assertIn("Файлы эксперта", parsed["summary"])
        self.assertNotIn("Учтено в версии", parsed["summary"])
        self.assertNotIn("Вслух", parsed["summary"])
        questions = [item["text"] for item in parsed["questions"]]
        self.assertEqual(len(questions), 3, questions)
        self.assertTrue(any("цена набора" in text and "50" in text and "55" in text
                            for text in questions), questions)
        self.assertEqual(parsed["artifacts"],
                         [{"path": "tz-for-agent-team", "label": "навык tz-for-agent-team"}])

    def test_not_accounted(self):
        parsed = reaction_mod.parse_leader_text(
            "[Руководитель · свод] Автообновление проверено: новых событий нет.")
        self.assertIsNone(parsed["version"])
        self.assertFalse(parsed["accounted"])
        self.assertEqual(parsed["summary"], "Автообновление проверено: новых событий нет.")

    def test_decision_reaction_without_version(self):
        parsed = reaction_mod.parse_leader_text(
            "[Руководитель · реакция на решение d_1a2b3c4d] Учтено: менять ничего не нужно.")
        self.assertTrue(parsed["accounted"])
        self.assertIsNone(parsed["version"])
        self.assertEqual(parsed["summary"], "менять ничего не нужно.")

    def test_question_without_vsluh(self):
        parsed = reaction_mod.parse_leader_text(
            "[Руководитель · вопрос] Какой срок поставки считать рабочим — 3 или 5 дней?")
        self.assertFalse(parsed["accounted"])
        self.assertTrue(parsed["questions"])
        self.assertIn("срок", parsed["questions"][0]["text"])


class ReactionStateTest(unittest.TestCase):
    """Состояния выводим из доказательств: карточка, комментарий, версия."""

    def _note(self, status="done", summary="", metadata=None, at=1004) -> dict:
        return {"id": "t_note1", "created_at": at, "status": status,
                "body": "СООБЩЕНИЕ ЧЕЛОВЕКА: цена набора — 50 или 55 R$",
                "runs": [{"status": "done", "outcome": "completed", "summary": summary,
                          "ended_at": at + 120, "metadata": metadata or "{}"}]}

    def test_accounted_reference(self):
        msg = _human("[обсуждение свода v29]\n1) Вот смотри, цена набора — 50 или 55 R$?")
        note = self._note(metadata='{"svod_feedback": {"ids": ["sf_6"], "version": 29}}')
        store = _store("Вот смотри, цена набора — 50 или 55 R$?")
        thread = [msg, _leader(LEADER_SVOD, 1200, item_id="c1200")]
        out = reaction_mod.reaction_for(msg, lead=LEAD, thread=thread, notes=[note],
                                        store=store, root=RID)
        self.assertEqual(out["state"], "accounted")
        self.assertEqual(out["version"], 30)
        self.assertEqual(out["card_id"], "t_note1")
        self.assertEqual(out["at"], 1200)
        self.assertTrue(any("цена набора" in q["text"] for q in out["questions"]))
        self.assertTrue(out["summary"].startswith("Файлы эксперта"))

    def test_reading_while_card_running(self):
        msg = _human("[Михаил · уточнение] Добавьте срок поставки в ТЗ.")
        note = self._note(status="running", at=1004)
        note["body"] = "СООБЩЕНИЕ ВЛАДЕЛЬЦА: Добавьте срок поставки в ТЗ."
        out = reaction_mod.reaction_for(msg, lead=LEAD, thread=[msg], notes=[note],
                                        store={}, root=RID)
        self.assertEqual(out["state"], "reading")
        self.assertEqual(out["card_id"], "t_note1")

    def test_needs_you_when_leader_asks(self):
        msg = _human("[Михаил · уточнение] Сделайте смету на упаковку.")
        note = self._note(at=1004)
        note["body"] = "СООБЩЕНИЕ ВЛАДЕЛЬЦА: Сделайте смету на упаковку."
        comment = _leader("[Руководитель · вопрос] Какой тираж считать первым — 100 или 300?", 1300)
        out = reaction_mod.reaction_for(msg, lead=LEAD, thread=[msg, comment], notes=[note],
                                        store={}, root=RID)
        self.assertEqual(out["state"], "needs_you")
        self.assertTrue(out["questions"])

    def test_none_without_evidence(self):
        msg = _human("[Михаил · согласен с пунктом] «Сроки»", at=1500)
        out = reaction_mod.reaction_for(msg, lead=LEAD, thread=[msg], notes=[], store={}, root=RID)
        self.assertEqual(out["state"], "none")
        self.assertIsNone(out["version"])

    def test_foreign_decision_id_is_not_attached(self):
        msg = _human("[Михаил · решение d_1111aaaa «Срок 21 день»] Принять", at=1000)
        comment = _leader("[Руководитель · реакция на решение d_2222bbbb] Учтено: менять ничего.",
                          1100)
        out = reaction_mod.reaction_for(msg, lead=LEAD, thread=[msg, comment], notes=[],
                                        store={}, root=RID)
        self.assertNotEqual(out["state"], "accounted", "чужая реакция приклеена")

    def test_own_decision_id_is_attached(self):
        msg = _human("[Михаил · решение d_2222bbbb «Срок 21 день»] Принять", at=1000)
        comment = _leader("[Руководитель · реакция на решение d_2222bbbb] Учтено: менять ничего.",
                          1100)
        out = reaction_mod.reaction_for(msg, lead=LEAD, thread=[msg, comment], notes=[],
                                        store={}, root=RID)
        self.assertEqual(out["state"], "accounted")
        self.assertIsNone(out["version"])


class AttachTest(unittest.TestCase):
    """attach: reaction у каждого человека, last_reaction_at — по итогу."""

    def test_attach_sets_fields(self):
        import json
        import tempfile
        from types import SimpleNamespace

        tmp = tempfile.mkdtemp(prefix="w36k1-attach-")
        state = Path(tmp) / "state" / "svod-feedback"
        state.mkdir(parents=True, exist_ok=True)
        (state / ("%s.json" % RID)).write_text(json.dumps({
            "rid": RID, "next_id": 7,
            "items": [{"id": "sf_6", "at": 995,
                       "text": "Вот смотри, цена набора — 50 или 55 R$?",
                       "status": "answered", "answered_in": 30}],
        }, ensure_ascii=False), encoding="utf-8")
        cfg = SimpleNamespace(data_dir=Path(tmp), state_dir=Path(tmp) / "state")

        human = _human("[обсуждение свода v29]\n1) Вот смотри, цена набора — 50 или 55 R$?")
        human2 = _human("[Михаил · согласен с пунктом] «Сроки»", at=1600)
        leader = _leader(LEADER_SVOD, 1200, item_id="c1200")
        note = {"id": "t_note1", "created_at": 1004, "status": "done",
                "body": "СООБЩЕНИЕ ЧЕЛОВЕКА: цена набора — 50 или 55 R$",
                "runs": [{"status": "done", "outcome": "completed", "summary": "Итог",
                          "ended_at": 1200,
                          "metadata": '{"svod_feedback": {"ids": ["sf_6"]}}'}]}
        detail = {"thread": [human, human2, leader]}
        original = reaction_mod._note_cards
        reaction_mod._note_cards = lambda cfg, room, rid: [note]   # noqa: SLF001 - подмена
        try:
            reaction_mod.attach(cfg, {"id": "cafe", "board": "team",
                                      "orchestrator": LEAD}, RID, detail)
        finally:
            reaction_mod._note_cards = original
        self.assertIn("reaction", human)
        self.assertEqual(human["reaction"]["state"], "accounted")
        self.assertEqual(human["reaction"]["version"], 30)
        self.assertEqual(human2["reaction"]["state"], "none")
        self.assertEqual(detail["last_reaction_at"], 1200)


class LiveCopyReferenceTest(unittest.TestCase):
    """Эталон K1 на КОПИИ боевых данных (пропускается, если копии нет).

    Копия — ``C:/TeamRoom/Team/w36-p2/data`` (или путь из TEAMROOM_W36_DATA).
    Доска читается ``mode=ro``: тест ничего не пишет и не запускает моделей.
    """

    @classmethod
    def setUpClass(cls):
        import dataclasses
        import os

        import server.config as config_mod
        import server.thread as thread_mod

        base = Path(os.environ.get("TEAMROOM_W36_DATA") or "C:/TeamRoom/Team/w36-p2/data")
        if not (base / "rooms.json").is_file():
            raise unittest.SkipTest("нет копии боевых данных: %s" % base)
        cfg = dataclasses.replace(config_mod.load(), data_dir=base,
                                  vault_dir=base / "Vault", vault_enabled=False)
        home = config_mod.real_hermes_home()
        cfg = dataclasses.replace(cfg, hermes_home=home, kanban_home=home, sandbox=False)
        rooms = json.loads((base / "rooms.json").read_text(encoding="utf-8"))["rooms"]
        cls.room = next(room for room in rooms if room.get("id") == "cafe")
        cls.cfg = cfg
        cls.detail = {"thread": thread_mod.get_thread(cfg, "t_65238442",
                                                      room=cls.room, board="team")}

    def test_sf6_reference(self):
        reaction_mod.attach(self.cfg, self.room, "t_65238442", self.detail)
        humans = [item for item in self.detail["thread"]
                  if item.get("author_kind") == "mikhail"]
        message = next(item for item in humans if item["at"] == 1796748033)
        reaction = message["reaction"]
        self.assertEqual(reaction["state"], "accounted")
        self.assertEqual(reaction["version"], 30)
        self.assertEqual(reaction["card_id"], "t_14c5a85f")
        texts = " ".join(question["text"] for question in reaction["questions"])
        self.assertIn("цена набора 4", texts)
        self.assertIn("50", texts)
        self.assertIn("55", texts)
        self.assertTrue(reaction["summary"])
        self.assertTrue(self.detail.get("last_reaction_at"))


if __name__ == "__main__":
    unittest.main()
