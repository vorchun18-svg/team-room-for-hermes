# -*- coding: utf-8 -*-
"""W32-регресс: «Принять» человека не теряется при чтении (обратная совместимость id).

До 1.9.0 id решения считался по СЫРОМУ тексту (``d_<хэш текста>``), с 1.9.0 — по
теме или номеру вопроса. Записи человека («Принять/Отклонить/Снять») остались под
прежними id, поэтому новая нумерация обязана их находить:

* решение с записью человека читается под ПРЕЖНИМ id и сохраняет статус;
* несколько переформулировок одной темы склеиваются в одно решение со статусом
  человека (копии — ``echo``, не ждут ответа и не считаются);
* хвосты закрытых задач в бэклоге не читаются как «open», если человек их решил.

Только нейтральная синтетика (кофейня), без живых данных.

    python -m unittest tests.test_w32_regress -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.answers as answers_mod        # noqa: E402
import server.normalize_base as base_mod    # noqa: E402
import server.normalize_meta as meta_mod    # noqa: E402
import server.read_view as view_mod         # noqa: E402
import server.stale as stale_mod            # noqa: E402

AT = 1793165000


def legacy_id(text: str) -> str:
    """id решения так, как его считала 1.8.0: хэш СЫРОГО текста."""
    return base_mod.stable_id("d", text)


def accept(text: str, at: int = AT) -> dict:
    """Запись человека «Принять» под ПРЕЖНИМ id (так она лежит в реестре)."""
    return {"kind": "decision", "decision_id": legacy_id(text), "decision_text": text,
            "action": "accept", "outcome": "accepted", "text": "Принять",
            "user_text": None, "at": at, "answered": True, "status": "sent"}


def reject(text: str, at: int = AT) -> dict:
    return {"kind": "decision", "decision_id": legacy_id(text), "decision_text": text,
            "action": "reject", "outcome": "rejected", "text": "Не так",
            "user_text": None, "at": at, "answered": True, "status": "sent"}


class OldIdsKeptTest(unittest.TestCase):
    """Решение с записью человека сохраняет статус и прежний id (W32-регресс §1)."""

    def setUp(self):
        # Свод «кофейни»: четыре решения с прежними пометками в тексте — именно так
        # выглядели строки, под которыми лежали записи человека (старый id считался
        # по СЫРОМУ тексту, поэтому у новой нумерации он другой).
        self.texts = [
            "Срок хранения зерна — 14 дней (владелец)",
            "Скидка на абонемент — 10% (q_cafe0001)",
            "Доставка по городу — только самовывоз",
            "Молоко: овсяное или обычное (владелец)",
        ]
        self.canon = {"decisions": meta_mod._decisions(
            [{"text": text, "status": "proposed"} for text in self.texts])}
        self.rows = view_mod.decisions(self.canon, "t_cafe01", AT)
        self.records = {
            legacy_id(self.texts[0]): accept(self.texts[0]),
            legacy_id(self.texts[1]): accept(self.texts[1]),
            legacy_id(self.texts[3]): reject(self.texts[3]),
        }

    def test_status_words_from_records_are_kept(self):
        out = answers_mod.reconcile_decisions(self.rows, self.records)
        by_text = {row["text"]: row for row in out if not row.get("echo")}
        clean = [meta_mod.decision_text(text) for text in self.texts]
        self.assertEqual(by_text[clean[0]]["status"], "accepted")
        self.assertEqual(by_text[clean[1]]["status"], "accepted")
        self.assertEqual(by_text[clean[3]]["status"], "rejected")
        self.assertEqual(by_text[clean[2]]["status"], "proposed",
                         "решение без записи человека остаётся предложенным")

    def test_old_id_is_not_renamed(self):
        out = answers_mod.reconcile_decisions(self.rows, self.records)
        ids = {row["id"] for row in out if not row.get("echo")}
        self.assertIn(legacy_id(self.texts[0]), ids,
                      "решение с записью читается под ПРЕЖНИМ id: %r" % ids)
        self.assertIn(legacy_id(self.texts[3]), ids)

    def test_counter_counts_only_open(self):
        out = answers_mod.reconcile_decisions(self.rows, self.records)
        detail = {"decisions": out}
        stale_mod.decorate(detail)
        self.assertEqual(detail["needs_you_count"]["decisions"], 1,
                         "ждёт слова только решение без записи человека")


class EchoCollapseTest(unittest.TestCase):
    """Копии одной темы — одно решение со статусом человека (W32-регресс §2)."""

    def test_reformulations_collapse_into_accepted_theme(self):
        base = "Скидка на абонемент — 10%"
        variants = [
            base,
            base + " (владелец)",
            base + " — принято",
            "Абонемент: скидка 10% для постоянных гостей",
        ]
        canon = {"decisions": [{"text": text, "status": "proposed"} for text in variants]}
        rows = view_mod.decisions(canon, "t_cafe02", AT)
        records = {legacy_id(base): accept(base)}
        out = answers_mod.reconcile_decisions(rows, records)
        themes = [row for row in out if str(row.get("status")) == "accepted"]
        self.assertEqual(len(themes), 1, "принятая тема одна: %r" % [(r["id"], r["status"]) for r in out])
        self.assertEqual(themes[0]["id"], legacy_id(base))
        copies = [row for row in out if row.get("echo")]
        self.assertTrue(copies, "переформулировки остаются копиями темы")
        for copy in copies:
            self.assertEqual(copy["status"], "superseded")
            self.assertEqual(copy["echo_of"], legacy_id(base))
            self.assertFalse(copy.get("needs_answer"))

    def test_two_people_words_same_theme_accepted_wins(self):
        base = "Молоко: овсяное или обычное"
        canon = {"decisions": [{"text": base, "status": "proposed"},
                               {"text": base + " (предложено)", "status": "proposed"}]}
        rows = view_mod.decisions(canon, "t_cafe03", AT)
        out = answers_mod.reconcile_decisions(rows, {legacy_id(base): accept(base)})
        self.assertEqual(sum(1 for r in out if r.get("status") == "accepted"), 1)
        self.assertEqual(sum(1 for r in out if r.get("status") == "proposed"), 0)


class BacklogOldIdsTest(unittest.TestCase):
    """Бэклог: статус пункта ищется по прежнему id и по теме (W32-регресс §3)."""

    def test_item_with_old_id_reads_as_accepted(self):
        text = "Срок хранения зерна — 14 дней"
        item_id = "t_cafe04:" + legacy_id(text)
        view = {"room": "cafe", "items": [{"id": item_id, "kind": "decision", "text": text,
                                           "status": "open", "source_request": "t_cafe04"}]}
        records = [{"root_id": "t_cafe04", "answers": {legacy_id(text): accept(text)}}]
        out = answers_mod.backlog_overlay(view, records)
        self.assertEqual(out["items"][0]["status"], "done")
        self.assertEqual(out["items"][0]["decision_status"], "accepted")

    def test_item_with_new_id_finds_record_by_theme(self):
        """Пункт уже с новым id, запись человека — под прежним: тема их связывает."""
        text = "Срок хранения зерна — 14 дней"
        new_id = meta_mod._decisions([{"text": text}])[0]["id"]
        view = {"room": "cafe", "items": [{"id": "t_cafe05:" + new_id, "kind": "decision",
                                           "text": text, "status": "open",
                                           "source_request": "t_cafe05"}]}
        records = [{"root_id": "t_cafe05", "answers": {legacy_id(text): accept(text)}}]
        out = answers_mod.backlog_overlay(view, records)
        self.assertEqual(out["items"][0]["status"], "done")
        self.assertEqual(out["items"][0]["decision_status"], "accepted")

    def test_leftover_of_closed_task_keeps_solved_status(self):
        text = "Скидка на абонемент — 10%"
        view = {"room": "cafe", "items": [{"id": "t_cafe06:" + legacy_id(text),
                                           "kind": "decision", "text": text,
                                           "status": "open", "source_request": "t_cafe06"}]}
        records = [{"root_id": "t_cafe06", "answers": {legacy_id(text): accept(text)}}]
        out = answers_mod.backlog_overlay(view, records,
                                          {"t_cafe06": {"accepted": True, "status": "accepted"}})
        self.assertEqual(out["closed_leftovers"]["count"], 1)
        self.assertEqual(out["closed_leftovers"]["items"][0]["status"], "done",
                         "в хвосте закрытой задачи решённый пункт не «open»")


class ThemeIdsTest(unittest.TestCase):
    """Новая нумерация — по теме: две записи оформления дают один id (Д57)."""

    def test_decoration_does_not_change_id(self):
        first = view_mod.decisions({"decisions": [{"text": "Скидка на абонемент — 10%"}]},
                                   "t_cafe07", AT)[0]["id"]
        second = view_mod.decisions({"decisions": [{"text": "Скидка на абонемент — 10% (владелец)"}]},
                                    "t_cafe07", AT)[0]["id"]
        self.assertEqual(first, second)
        self.assertNotEqual(first, legacy_id("Скидка на абонемент — 10%"),
                            "новая нумерация — тема, а не сырой текст")


if __name__ == "__main__":
    unittest.main()
