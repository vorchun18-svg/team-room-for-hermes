# -*- coding: utf-8 -*-
"""W34-C1: доставка ввода, «идёт работа», открытые пункты ТЗ, имя владельца (K3).

Проверяется поведение, а не наличие полей:

* журнал доставки пишется и читается (временный каталог состояния);
* длинное сообщение НЕ режется молча: части складываются в исходный текст;
* состояние доставки выводится из доказательств (карточка, реакция, версия);
* `activity` — working / waiting_human / idle по дереву задачи и вопросам;
* «Согласовать» с открытыми пунктами — отказ со СПИСКОМ, без них — можно;
* подпись владельца: по умолчанию «Вы», меняется, пустая — отказ, id `mikhail`;
* `set_owner_name` есть в `ACTION_ALLOWED` (интерфейс не получит «неизвестное действие»).

    python -m unittest tests.test_w34_delivery -v

Данные вымышленные (кофейня, химчистка, грузоперевозки), модели не вызываются.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
for path in (str(ROOT), str(ROOT / "tools")):
    if path not in sys.path:
        sys.path.insert(0, path)

import server.delivery as delivery_mod       # noqa: E402
import server.task_spec as spec_mod          # noqa: E402
import server.thread as thread_mod           # noqa: E402
from server.app_common import ACTION_ALLOWED  # noqa: E402


def _cfg(tmp: str):
    return SimpleNamespace(state_dir=Path(tmp), data_dir=Path(tmp))


class OwnerTest(unittest.TestCase):
    """Д79: подпись владельца — настройка, внутренний id не меняется."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="w34c1-owner-")
        self.cfg = _cfg(self.tmp)

    def tearDown(self):
        for name in ("owner.json",):
            path = Path(self.tmp) / name
            if path.exists():
                os.remove(path)

    def test_default_is_vy(self):
        self.assertEqual(delivery_mod.owner(self.cfg), {"id": "mikhail", "name": "Вы"})

    def test_set_and_read(self):
        payload = delivery_mod.set_owner(self.cfg, "  Мария   Петровна ")
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["viewer"], {"id": "mikhail", "name": "Мария Петровна"})
        self.assertEqual(delivery_mod.owner(self.cfg)["name"], "Мария Петровна")
        self.assertEqual(delivery_mod.owner(self.cfg)["id"], "mikhail", "id не переименовывается")

    def test_empty_refused(self):
        with self.assertRaises(ValueError):
            delivery_mod.set_owner(self.cfg, "   ")
        self.assertEqual(delivery_mod.owner(self.cfg)["name"], "Вы", "подпись не пропала")

    def test_action_allowed(self):
        self.assertIn("set_owner_name", ACTION_ALLOWED)


class SplitTest(unittest.TestCase):
    """Д80: длинное сообщение делится на части без потери знаков."""

    def test_short_untouched(self):
        self.assertEqual(thread_mod._split_text("коротко"), ["коротко"])

    def test_long_no_loss(self):
        text = ("абзац про кофейню и химчистку. " * 500).strip()       # ≈ 15 000 знаков
        parts = thread_mod._split_text(text, limit=1000)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(part) <= 1000 for part in parts), "часть длиннее предела")
        self.assertEqual("".join(part.strip() for part in parts).replace(" ", ""),
                         text.replace(" ", ""), "знаки потеряны при делении")

    def test_card_body_has_every_part(self):
        """Тело карточки руководителю содержит ВСЕ части, а не первые 4000 знаков."""
        long_text = "строка замечания номер %02d\n" * 300 % tuple(range(300))
        body = thread_mod.build_svod_feedback_body(
            _cfg(tempfile.mkdtemp(prefix="w34c1-body-")), {"id": "cafe", "title": "Кофейня"},
            "t_9f3c2a10", {"id": "t_9f3c2a10", "title": "Учёт заказов", "status": "running"},
            [{"id": "sf_1", "text": long_text}], version=2, lead="team-director")
        self.assertIn("часть 1 из", body, "нет пометки о частях")
        self.assertIn("строка замечания номер 299", body, "хвост сообщения потерян")
        self.assertNotIn("[:4000]", body)


class DeliveryStateTest(unittest.TestCase):
    """Состояния доставки — по доказательствам, а не по обещаниям."""

    def setUp(self):
        self.cfg = _cfg(tempfile.mkdtemp(prefix="w34c1-state-"))
        self.item = {"id": "c1", "at": 1000, "author_kind": "mikhail", "text": "текст" * 100}

    def _state(self, **kwargs):
        base = dict(human_items=[self.item], cards=[], versions=[], journal={})
        base.update(kwargs)
        return delivery_mod.delivery_for(self.cfg, "t_9f3c2a10", self.item, **base)

    def test_sent_when_nothing(self):
        out = self._state()
        self.assertEqual(out["state"], "sent")
        self.assertEqual(out["chars"], 500)
        self.assertEqual(out["chars_delivered"], 500)
        self.assertFalse(out["truncated"])

    def test_working_card(self):
        out = self._state(cards=[{"id": "t_9f3c2a11", "status": "running"}],
                          journal={"c1": {"card_id": "t_9f3c2a11"}})
        self.assertEqual(out["state"], "working")
        self.assertEqual(out["card_id"], "t_9f3c2a11")

    def test_accounted_version(self):
        out = self._state(cards=[{"id": "t_9f3c2a11", "status": "done", "finished_at": 1200}],
                          journal={"c1": {"card_id": "t_9f3c2a11"}},
                          versions=[(4, 1500)])
        self.assertEqual(out["state"], "accounted")
        self.assertEqual(out["version_accounted"], 4)

    def test_not_accounted(self):
        out = self._state(cards=[{"id": "t_9f3c2a11", "status": "done", "finished_at": 1200}],
                          journal={"c1": {"card_id": "t_9f3c2a11"}}, versions=[])
        self.assertEqual(out["state"], "not_accounted")
        self.assertIn("не учтено", out["reason"])

    def test_failed(self):
        out = self._state(cards=[{"id": "t_9f3c2a11", "status": "failed"}],
                          journal={"c1": {"card_id": "t_9f3c2a11"}})
        self.assertEqual(out["state"], "failed")

    def test_copy_card_found_by_text(self):
        copy = {"id": "c2", "at": 1060, "author_kind": "mikhail", "text": self.item["text"],
                "task_id": "t_9f3c2a12"}
        out = self._state(human_items=[self.item, copy],
                          cards=[{"id": "t_9f3c2a12", "status": "queued"}])
        self.assertEqual(out["card_id"], "t_9f3c2a12")
        self.assertEqual(out["state"], "working")

    def test_truncated_flag_from_journal(self):
        out = self._state(journal={"c1": {"chars_delivered": 10, "truncated": True}})
        self.assertEqual(out["chars_delivered"], 10)
        self.assertTrue(out["truncated"])


class ActivityTest(unittest.TestCase):
    """K3: работа идёт, пока есть незавершённые карточки задачи."""

    def test_working(self):
        detail = {"created_at": 1, "tree": [{"id": "t_a", "status": "done", "started_at": 10},
                                            {"id": "t_b", "status": "running", "started_at": 20}]}
        act = delivery_mod.activity_of(detail)
        self.assertEqual(act["state"], "working")
        self.assertEqual((act["steps_total"], act["steps_done"]), (2, 1))
        self.assertEqual(act["since"], 20)
        self.assertEqual([c["id"] for c in act["cards"]], ["t_b"])

    def test_waiting_human(self):
        detail = {"created_at": 5, "tree": [{"id": "t_a", "status": "done"}],
                  "open_questions": [{"id": "q1", "state": "open", "text": "Что раньше?"}]}
        act = delivery_mod.activity_of(detail)
        self.assertEqual(act["state"], "waiting_human")
        self.assertIn("1", act["label"])

    def test_idle(self):
        act = delivery_mod.activity_of({"created_at": 5, "tree": [{"id": "t_a", "status": "done"}]})
        self.assertEqual(act["state"], "idle")


class SpecOpenItemsTest(unittest.TestCase):
    """Д77 г: «Согласовать» с открытыми пунктами — отказ СО СПИСКОМ."""

    def setUp(self):
        self.cfg = _cfg(tempfile.mkdtemp(prefix="w34c1-spec-"))
        self.room = {"id": "cafe", "title": "Кофейня", "orchestrator": "team-director"}

    def test_open_items_question_and_plan(self):
        question = {"id": "c1", "at": 10, "author_kind": "agent", "author": "team-director",
                    "text": "[Руководитель · вопрос] Что раньше — витрина или доставка?"}
        detail = {"thread": [question],
                  "plan": {"items": [{"id": "p1", "text": "Собрать заявки", "status": "proposed"},
                                     {"id": "p2", "text": "Посчитать маршруты", "status": "agreed"}]}}
        items = spec_mod.open_items(self.cfg, self.room, "t_9f3c2a10", detail=detail)
        kinds = sorted(item["kind"] for item in items)
        self.assertIn("plan_item", kinds)
        for item in items:
            self.assertTrue(item["id"] and item["title"] and item["anchor"]["id"],
                            "у открытого пункта обязан быть якорь")

    def test_approve_flags(self):
        self.assertEqual(spec_mod._approve_flags("draft", []), (True, ""))
        can, reason = spec_mod._approve_flags("draft", [{"id": "p1"}])
        self.assertFalse(can)
        self.assertIn("открытых пунктов — 1", reason)
        self.assertFalse(spec_mod._approve_flags("none", [])[0])
        self.assertFalse(spec_mod._approve_flags("approved", [])[0])


class DeclaredVersionTest(unittest.TestCase):
    """Д77 б: объявление «ТЗ vN» в ленте — только явная версия, без ложных чисел."""

    def test_cases(self):
        cases = [("Выпущены ТЗ v3 (18 пунктов)", 3),
                 ("ТЗ версии 2 не было части диктовок", 2),
                 ("версия 2 ТЗ", 2),
                 ("ТЗ 2026 год", 0),
                 ("в ТЗ 12 пунктов", 0),
                 ("ТЗ v202", 0),
                 ("ТЗ — v16", 16)]
        for text, expected in cases:
            self.assertEqual(spec_mod._declared_version([{"text": text}]), expected, text)


class LegacyMergeTest(unittest.TestCase):
    """Поле `delivery` уже писала волна 33 (свод): старое состояние переводим, поля целы."""

    def test_applied_becomes_accounted(self):
        base = {"state": "applied", "version": 7, "cards": ["t_x"], "text": "Учтено в версии 7"}
        out = {"state": "sent", "chars": 5, "chars_delivered": 5, "truncated": False,
               "card_id": None, "version_accounted": 0, "reason": "", "at": 1}
        merged = delivery_mod._merge_legacy(base, out)
        self.assertEqual(merged["state"], "accounted")
        self.assertEqual(merged["version_accounted"], 7)
        self.assertEqual(merged["cards"], ["t_x"], "поле волны 33 сохранено")
        self.assertEqual(merged["chars"], 5, "поле K3 добавлено")

    def test_waiting_becomes_sent_with_text(self):
        merged = delivery_mod._merge_legacy({"state": "waiting", "text": "Ждёт обновления свода"},
                                            {"state": "sent", "reason": "", "chars": 1,
                                             "chars_delivered": 1, "truncated": False,
                                             "card_id": None, "version_accounted": 0, "at": 1})
        self.assertEqual(merged["state"], "sent")
        self.assertIn("Ждёт обновления свода", merged["reason"])

    def test_declined_becomes_not_accounted(self):
        merged = delivery_mod._merge_legacy({"state": "declined", "text": "Не учтено — авто выключено"},
                                            {"state": "sent", "reason": "", "chars": 1,
                                             "chars_delivered": 1, "truncated": False,
                                             "card_id": None, "version_accounted": 0, "at": 1})
        self.assertEqual(merged["state"], "not_accounted")


class JournalTest(unittest.TestCase):
    """Журнал приложения — вторая опора доставки (карточка и длины)."""

    def test_record_and_map(self):
        cfg = _cfg(tempfile.mkdtemp(prefix="w34c1-journal-"))
        delivery_mod.record(cfg, "t_9f3c2a10", "c7", card_id="t_9f3c2a11",
                            chars=120, chars_delivered=120, truncated=False)
        delivery_mod.record(cfg, "t_9f3c2a10", "c8", card_id="t_9f3c2a12", chars=5)
        delivery_mod.record(cfg, "t_5c8e4a02", "c9", card_id="t_5c8e4a03", chars=9)
        got = delivery_mod.journal_map(cfg, "t_9f3c2a10")
        self.assertEqual(sorted(got), ["c7", "c8"], "чужая задача не попадает")
        self.assertEqual(got["c7"]["card_id"], "t_9f3c2a11")


if __name__ == "__main__":
    unittest.main()
