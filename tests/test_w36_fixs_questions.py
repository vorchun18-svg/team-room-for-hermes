# -*- coding: utf-8 -*-
"""Доводчик W36 (P1-2): «Вслух» без машинного JSON + вид пункта (ask/note).

Проверяется:

* ``_split_vsluh`` обрезает остаток по первому ```-блоку или JSON-объекту;
* каждый пункт ``questions`` получает ``kind``: ``ask`` (нужен ответ человека)
  или ``note`` (просто сказано вслух);
* на копии боевых данных у c1721 в вопросах нет ```json и есть оба вида.

    python -m unittest tests.test_w36_fixs_questions -v
"""
from __future__ import annotations

import dataclasses
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.reaction as reaction_mod       # noqa: E402


class SplitVsluhTest(unittest.TestCase):
    def test_code_block_is_cut(self):
        text = ('(1) Какой срок поставки? '
                '(2) Сверка по v1 устарела. ```json {"tz": {"title": "ТЗ"}} ```')
        items = reaction_mod._split_vsluh(text)          # noqa: SLF001 - чистая функция
        self.assertEqual(len(items), 2, items)
        self.assertIn("срок поставки", items[0])
        self.assertIn("Сверка по v1 устарела", items[1])
        self.assertNotIn("```", " ".join(items))
        self.assertNotIn("tz", " ".join(items))

    def test_json_object_without_code_fence_is_cut(self):
        items = reaction_mod._split_vsluh('(1) Проверить упаковку. {"tz": {"title": "X"}}')
        self.assertEqual(items, ["Проверить упаковку"])

    def test_plain_text_kept_whole(self):
        items = reaction_mod._split_vsluh("(1) Вопрос про цену? (2) И про срок.")
        self.assertEqual(items, ["Вопрос про цену?", "И про срок"])


class QuestionKindTest(unittest.TestCase):
    def test_ask_markers(self):
        for text in ("Какой срок поставки?", "это решение за вами",
                     "расхождение не снято: цена 50 или 55", "Нужно ваше решение",
                     "уточните срок", "выберите вариант"):
            self.assertEqual(reaction_mod._question_kind(text), "ask", text)  # noqa: SLF001

    def test_note_markers(self):
        for text in ("в своде убрал неверное «18 из 18»",
                     "задание для кодера v16 не удалял",
                     "v18 в разработку не запускал"):
            self.assertEqual(reaction_mod._question_kind(text), "note", text)  # noqa: SLF001

    def test_parse_leader_text_questions_have_kind(self):
        parsed = reaction_mod.parse_leader_text(
            "[Руководитель · свод] Учтено в версии 3. Свод обновлён.\n"
            "Вслух: (1) цена набора — 50 или 55 R$? "
            "(2) я убрал неверное «18 из 18».")
        kinds = [item["kind"] for item in parsed["questions"]]
        self.assertEqual(kinds, ["ask", "note"], parsed["questions"])
        self.assertTrue(all(item["text"] for item in parsed["questions"]))


def _copy_base() -> Path:
    env = os.environ.get("TEAMROOM_W36_DATA")
    candidates = [Path(env)] if env else []
    candidates += [Path("C:/TeamRoom/Team/w36-fixs/data"), Path("C:/TeamRoom/Team/w36-crit/data"),
                   Path("C:/TeamRoom/Team/w36-p2/data")]
    for base in candidates:
        if (base / "rooms.json").is_file():
            return base
    return Path("C:/TeamRoom/Team/w36-fixs/data")


class LiveCopyQuestionsTest(unittest.TestCase):
    """c1721: третий «вопрос» больше не машинный JSON (P1-2)."""

    @classmethod
    def setUpClass(cls):
        import server.config as config_mod
        import server.thread as thread_mod

        base = _copy_base()
        if not (base / "rooms.json").is_file():
            raise unittest.SkipTest("нет копии боевых данных: %s" % base)
        cfg = dataclasses.replace(config_mod.load(), data_dir=base,
                                  vault_dir=base / "Vault", vault_enabled=False)
        home = config_mod.real_hermes_home()
        cfg = dataclasses.replace(cfg, hermes_home=home, kanban_home=home, sandbox=False)
        rooms = json.loads((base / "rooms.json").read_text(encoding="utf-8"))["rooms"]
        room = next(item for item in rooms if item.get("id") == "cafe")
        detail = {"thread": thread_mod.get_thread(cfg, "t_65238442", room=room, board="team")}
        reaction_mod.attach(cfg, room, "t_65238442", detail)
        cls.message = next(item for item in detail["thread"]
                           if item.get("id") == "c1721" and item.get("author_kind") == "mikhail")

    def test_no_machine_json_in_questions(self):
        questions = self.message["reaction"]["questions"]
        self.assertTrue(questions)
        for question in questions:
            self.assertNotIn("```", question["text"])
            self.assertNotIn('{"', question["text"])
            self.assertNotIn("json", question["text"].lower())

    def test_question_kinds_on_copy(self):
        questions = self.message["reaction"]["questions"]
        for question in questions:
            self.assertIn(question["kind"], ("ask", "note"), question)
        self.assertIn("note", {question["kind"] for question in questions})
        notes = [q["text"] for q in questions if q["kind"] == "note"]
        self.assertTrue(any("Атлас пересверяет" in text for text in notes), notes)


if __name__ == "__main__":
    unittest.main()
