# -*- coding: utf-8 -*-
"""Доводчик W36 (P1-1): итог руководителя привязан к СВОЕМУ сообщению.

Проверяется принцип «ничего не выдумывать»:

* склеенная карточка «Уточнение» (несколько сообщений) не отдаёт свой итог
  каждому сообщению;
* итог, называющий чужой q_/d_/sf_, не приклеивается;
* итог без идентификаторов привязывается только к карточке с ОДНИМ сообщением
  (или к ответу по времени, у которого один адресат);
* непустой ``summary`` и состояние ``received`` не встречаются вместе;
* у ``received`` нет даты ответа (``at`` пустой);
* эталон на копии боевых данных: sf_6 (c1759) — accounted v30 с вопросом про
  цену набора 4; c1631, c1669, c1598 больше не получают чужой итог.

    python -m unittest tests.test_w36_fixs_binding -v

Данные вымышленные (кофейня/химчистка), модели не вызываются.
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

LEAD = "team-director"
RID = "t_1a2b3c4d"


def _human(text: str, at: int = 1000, msg_id: str = "c1", task_id: str = RID) -> dict:
    return {"id": msg_id, "at": at, "author_kind": "mikhail", "author": "mikhail",
            "author_label": "Вы", "text": text, "task_id": task_id, "kind": "message"}


def _note(note_id: str, summary: str, at: int = 1100, body: str = "") -> dict:
    return {"id": note_id, "created_at": at - 60, "status": "done", "body": body,
            "runs": [{"status": "done", "outcome": "completed", "summary": summary,
                      "ended_at": at, "metadata": "{}"}]}


def _reaction(item: dict, thread: list, notes: list) -> dict:
    return reaction_mod.reaction_for(item, lead=LEAD, thread=thread, notes=notes,
                                     store={}, root=RID)


class GluedCardTest(unittest.TestCase):
    """Несколько сообщений в одной карточке — итог карточки не общий."""

    def test_glued_card_does_not_share_run_summary(self):
        msg1 = _human("Добавьте срок поставки в ТЗ.", at=1000, msg_id="c1", task_id="t_note1")
        msg2 = _human("А ещё проверьте упаковку.", at=1002, msg_id="c2", task_id="t_note1")
        note = _note("t_note1", "Решение d_1111aaaa принято. Карточки менять не нужно.")
        thread = [msg1, msg2]
        for message in (msg1, msg2):
            out = _reaction(message, thread, [note])
            self.assertEqual(out["state"], "received", message["id"])
            self.assertEqual(out["summary"], "", message["id"])
            self.assertEqual(out["questions"], [], message["id"])
            self.assertEqual(out["artifacts"], [], message["id"])
            self.assertIsNone(out["at"], message["id"])

    def test_glued_card_binds_summary_naming_own_id(self):
        msg1 = _human("[Михаил · ответ на вопрос q_aaaa1111 «цена?»] 50 R$",
                      at=1000, msg_id="c1", task_id="t_note2")
        msg2 = _human("И ещё вопрос про упаковку.", at=1002, msg_id="c2", task_id="t_note2")
        note = _note("t_note2", "Ответ по q_aaaa1111 принят: цена 50 R$. Карточки не менялись.")
        out = _reaction(msg1, [msg1, msg2], [note])
        self.assertEqual(out["state"], "accounted")
        self.assertIn("q_aaaa1111", out["summary"])

    def test_single_message_card_attaches_summary_without_ids(self):
        msg = _human("Добавьте срок поставки в ТЗ.", at=1000, msg_id="c1", task_id="t_note3")
        note = _note("t_note3", "Работа пересмотрена: срок поставки добавлен в ТЗ.", at=1100,
                     body="СООБЩЕНИЕ: Добавьте срок поставки в ТЗ.")
        out = _reaction(msg, [msg], [note])
        self.assertEqual(out["state"], "accounted")
        self.assertIn("срок поставки", out["summary"])
        self.assertEqual(out["at"], 1100)

    def test_single_message_card_rejects_foreign_id(self):
        msg = _human("Добавьте срок поставки в ТЗ.", at=1000, msg_id="c1", task_id="t_note4")
        note = _note("t_note4", "Решение d_9999bbbb принято. Карточки менять не нужно.")
        out = _reaction(msg, [msg], [note])
        self.assertEqual(out["state"], "received")
        self.assertEqual(out["summary"], "")
        self.assertIsNone(out["at"])

    def test_summary_and_received_are_exclusive(self):
        msg1 = _human("Добавьте срок поставки в ТЗ.", at=1000, msg_id="c1", task_id="t_note5")
        msg2 = _human("И ещё проверьте упаковку.", at=1002, msg_id="c2", task_id="t_note5")
        note = _note("t_note5", "Работа пересмотрена: всё добавлено.", at=1100)
        for message in (msg1, msg2):
            out = _reaction(message, [msg1, msg2], [note])
            self.assertFalse(out["summary"] and out["state"] == "received",
                             (message["id"], out))


class DirectReplyTest(unittest.TestCase):
    """Комментарий на корне по времени: один адресат — итог привязан."""

    def test_direct_reply_is_bound(self):
        msg = _human("Добавьте срок поставки в ТЗ.", at=1000)
        comment = {"id": "c1100", "at": 1100, "author_kind": "agent", "author": LEAD,
                   "author_label": "Руководитель", "kind": "comment", "task_id": RID,
                   "text": "[Руководитель · свод] Учтено в версии 2. Срок поставки добавлен в ТЗ."}
        out = _reaction(msg, [msg, comment], [])
        self.assertEqual(out["state"], "accounted")
        self.assertEqual(out["version"], 2)
        self.assertIn("Срок поставки", out["summary"])


def _copy_base() -> Path:
    """Копия боевых данных: TEAMROOM_W36_DATA, затем свежая/критик/P2."""
    env = os.environ.get("TEAMROOM_W36_DATA")
    candidates = [Path(env)] if env else []
    candidates += [Path("C:/TeamRoom/Team/w36-fixs/data"), Path("C:/TeamRoom/Team/w36-crit/data"),
                   Path("C:/TeamRoom/Team/w36-p2/data")]
    for base in candidates:
        if (base / "rooms.json").is_file():
            return base
    return Path("C:/TeamRoom/Team/w36-fixs/data")


class LiveCopyBindingTest(unittest.TestCase):
    """Эталон на КОПИИ боевых данных; доска — только ``sqlite mode=ro``."""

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
        cls.room = next(room for room in rooms if room.get("id") == "cafe")
        cls.cfg = cfg
        cls.detail = {"thread": thread_mod.get_thread(cfg, "t_65238442",
                                                      room=cls.room, board="team")}
        reaction_mod.attach(cfg, cls.room, "t_65238442", cls.detail)
        cls.by_id = {item.get("id"): item for item in cls.detail["thread"]
                     if item.get("author_kind") == "mikhail"}

    def test_foreign_summaries_are_gone(self):
        for msg_id in ("c1631", "c1669", "c1598"):
            item = self.by_id.get(msg_id)
            self.assertIsNotNone(item, msg_id)
            reaction = item["reaction"]
            self.assertEqual(reaction["state"], "received", msg_id)
            self.assertEqual(reaction["summary"], "", msg_id)
            self.assertEqual(reaction["questions"], [], msg_id)
            self.assertIsNone(reaction["at"], msg_id)

    def test_sf6_reference_kept(self):
        message = next(item for item in self.detail["thread"]
                       if item.get("author_kind") == "mikhail" and item.get("at") == 1796748033)
        reaction = message["reaction"]
        self.assertEqual(reaction["state"], "accounted")
        self.assertEqual(reaction["version"], 30)
        texts = " ".join(question["text"] for question in reaction["questions"])
        self.assertIn("цена набора 4", texts)
        self.assertIn("50", texts)
        self.assertIn("55", texts)
        self.assertTrue(reaction["summary"])

    def test_no_received_with_summary(self):
        for item in self.by_id.values():
            reaction = item["reaction"]
            self.assertFalse(reaction["summary"] and reaction["state"] == "received", item["id"])


if __name__ == "__main__":
    unittest.main()
