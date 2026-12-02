"""W34-G1 (P2): ОДИН счётчик «не на той модели» — health, «Проверки системы», задача.

Что доказываем:
  * число в ``health``/«Проверках» — сумма по комнатам, и каждая комната считается
    той же функцией ``thread_usage.summarize`` (через ``room_summary``), что и
    деталь задачи;
  * при сборке пункта «Контроль моделей» поле ``wrong_model`` не теряется —
    иначе «Проверки» показывали одно, а задача другое;
  * разница «3 против 2» — это ВЫБОРКА (вся комната против карточек задачи), а
    не второй источник: подпись выборки живёт на экране (см.
    ``tests/diagnostics.test.mjs``, ``wrongScopeNote``).
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import diagnostics, model_guard, thread_usage  # noqa: E402
from tests.helpers import Sandbox  # noqa: E402


def _wrong(count: int, tokens: int = 0, text: str = "") -> dict:
    return {
        "count": int(count), "tokens": int(tokens), "cost_usd": 0.0,
        "wrong": int(count), "restarts": 0, "label_only": 0, "text": text,
    }


class SharedCounterTests(unittest.TestCase):
    """Счётчик один; различается только выборка карточек."""

    @classmethod
    def setUpClass(cls):
        cls._sandbox = Sandbox()
        cls.sb = cls._sandbox.__enter__()
        cls.cfg = cls.sb.cfg

    @classmethod
    def tearDownClass(cls):
        cls._sandbox.__exit__(None, None, None)

    def test_health_is_sum_of_room_summaries(self):
        rooms = [{"id": "cafe", "title": "Кофейня"}, {"id": "laundry", "title": "Химчистка"}]

        def fake_room_summary(_cfg, room):
            count = 2 if room.get("id") == "cafe" else 1
            return {"wrong_model": _wrong(count, 100 * count)}

        with mock.patch.object(thread_usage, "room_summary", side_effect=fake_room_summary):
            out = thread_usage._compute_health(self.cfg, rooms)

        self.assertEqual(out["count"], 3, "итог = сумма по комнатам")
        self.assertEqual(out["tokens"], 300)
        self.assertEqual([r["count"] for r in out["by_room"]], [2, 1],
                         "по комнатам видно, откуда цифра: 2 + 1")

    def test_room_summary_is_the_same_source_as_task_detail(self):
        """И комната, и задача считаются через `summarize` — один источник."""
        room = {"id": "cafe"}
        seen = []

        def fake_summarize(_cfg, _room, ids, **_kw):
            seen.append(list(ids))
            return {"usage": {}, "wrong_model": _wrong(len(ids))}

        with mock.patch.object(thread_usage, "summarize", side_effect=fake_summarize), \
                mock.patch.object(thread_usage, "all_cards", return_value=["c1", "c2", "c3"]):
            room_data = thread_usage.room_summary(self.cfg, room)
            detail = {"id": "t_1", "tree": [{"id": "t_2"}]}
            thread_usage.attach(self.cfg, room, detail)

        self.assertEqual(room_data["wrong_model"]["count"], 3)
        self.assertEqual(detail["wrong_model"]["count"], 2, "в задаче — только её карточки")
        self.assertEqual(seen, [["c1", "c2", "c3"], ["t_1", "t_2"]])

    def test_diagnostics_item_keeps_wrong_model(self):
        payload = {
            "id": "model_guard", "title": "Контроль моделей", "status": "warn",
            "value": "Только предупреждения", "hint": "", "details": [],
            "wrong_model": _wrong(3, 97620542, "Карточек с не той моделью: 3"),
        }
        with mock.patch.object(model_guard, "diag_item", return_value=payload):
            item = diagnostics._model_guard_check(self.cfg, None)
        self.assertEqual(item["wrong_model"]["count"], 3, "поле не теряется при сборке пункта")
        self.assertEqual(item["wrong_model"]["text"], "Карточек с не той моделью: 3")


if __name__ == "__main__":
    unittest.main()
