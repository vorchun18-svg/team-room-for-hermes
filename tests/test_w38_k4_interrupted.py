# -*- coding: utf-8 -*-
"""Волна 38, K4 / Д113 — прерванная работа, «Продолжить работу», уведомление.

Проверяем:
* ``GET /api/rooms/<room>/interrupted`` считает только чтением доски: running/claimed
  с мёртвым pid или старым heartbeat и ready после разрыва (ошибка воркера);
  живая карточка в списке не появляется;
* группировка по корню задачи, поля ``root_id/title/cards/reason/pid_dead/since``;
* ``POST /api/requests/<rid>/resume`` возвращает карточки в очередь штатным путём
  ``engine_write`` с пометкой «возобновление», идемпотентно, с записью журнала;
* уведомление «Работа прервалась: N» уходит через notify (фейковый канал), работу
  не запускает.
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import interrupted as interrupted_mod  # noqa: E402
from server import notify as notify_mod           # noqa: E402
from tests.helpers import Sandbox, SimAgents       # noqa: E402

ROOM_ID = "cafe"


class InterruptedTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._stack = contextlib.ExitStack()
        cls.sb = cls._stack.enter_context(Sandbox())
        cls.cfg = cls.sb.cfg
        from server import app as app_mod
        from server import registry
        cls.app = app_mod.App(cls.cfg, port=0)
        cls.app.call("rooms", "seed_defaults", ((cls.cfg,), {}))
        cls.room = cls.app._room(ROOM_ID)
        cls.sa = SimAgents(cls.sb)
        cls.root = cls.sa.card("Проект: кофейня", "team-director", status="done",
                               tenant="room:cafe", created_by="Комната команды")
        registry.add_request(cls.cfg, ROOM_ID, {
            "root_id": cls.root, "title": "Проект: кофейня", "text": "Меню",
            "created_at": 1793000000, "kind": "root"})
        cls.dead = cls.sa.card("Подзадача: расчёт себестоимости", "coder", status="todo",
                               tenant="room:cafe", parent=cls.root)
        cls.broken = cls.sa.card("Подзадача: витрина", "ornith", status="todo",
                                 tenant="room:cafe", parent=cls.root)
        cls.alive = cls.sa.card("Подзадача: живая", "coder", status="todo",
                                tenant="room:cafe", parent=cls.root)
        cls._sql("UPDATE tasks SET status='running', worker_pid=?, started_at=?, "
                 "last_heartbeat_at=? WHERE id=?",
                 (999999, int(time.time()) - 3600, int(time.time()) - 3600, cls.dead))
        cls._sql("UPDATE tasks SET status='ready', last_failure_error=?, created_at=? WHERE id=?",
                 ("worker_lost: EOFError connection reset", int(time.time()) - 600, cls.broken))
        cls._sql("UPDATE tasks SET status='running', worker_pid=?, started_at=?, "
                 "last_heartbeat_at=? WHERE id=?",
                 (os.getpid(), int(time.time()), int(time.time()), cls.alive))

    @classmethod
    def _sql(cls, sql, params=()):
        con = cls.sa.connect()
        try:
            con.execute(sql, params)
            con.commit()
        finally:
            con.close()

    def test_01_collect_finds_only_broken_cards(self):
        data = interrupted_mod.collect(self.cfg, self.room)
        self.assertGreaterEqual(data["count"], 2)
        item = next(i for i in data["items"] if i["root_id"] == self.root)
        cards = {card["id"]: card for card in item["cards"]}
        self.assertEqual(set(cards), {self.dead, self.broken})
        self.assertNotIn(self.alive, cards, "живой воркер не прерван")
        self.assertTrue(cards[self.dead]["pid_dead"])
        self.assertIn("воркер", cards[self.dead]["reason"])
        self.assertEqual(cards[self.broken]["status"], "ready")
        self.assertTrue(cards[self.broken]["reason"].startswith("очередь после обрыва"))
        # живая карточка не попадает ни в один пункт списка
        for item in data["items"]:
            self.assertNotIn(self.alive, {c["id"] for c in item["cards"]})

    def test_02_route_returns_same_and_reads_only(self):
        status, payload, _headers = self.app.h_room_interrupted({}, {}, ROOM_ID)
        self.assertEqual(status, 200)
        self.assertGreaterEqual(payload["count"], 2)
        item = next(i for i in payload["items"] if i["root_id"] == self.root)
        self.assertEqual({c["id"] for c in item["cards"]}, {self.dead, self.broken})
        # маршрут не запускает работу: статусы карточек на доске прежние
        self.assertEqual(self.sa.card_status(self.dead), "running")
        self.assertEqual(self.sa.card_status(self.broken), "ready")

    def test_03_resume_reclaims_and_is_idempotent(self):
        from server import engine_write, delivery
        calls = []
        orig_reclaim, orig_act = engine_write.card_reclaim, engine_write.act
        orig_record = delivery.record

        def fake_reclaim(cfg, board, task_id, reason=""):
            calls.append(("reclaim", task_id, reason))
            self._sql("UPDATE tasks SET status='ready', worker_pid=NULL, "
                      "last_failure_error=NULL WHERE id=?", (task_id,))
            return {"ok": True}

        def fake_act(cfg, board, root_id, action, **kw):
            calls.append(("act", action, kw.get("task_id")))
            self._sql("UPDATE tasks SET status='ready', last_failure_error=NULL WHERE id=?",
                      (kw.get("task_id"),))
            return {"ok": True}

        records = []
        engine_write.card_reclaim, engine_write.act = fake_reclaim, fake_act
        delivery.record = lambda cfg, rid, item_id, **fields: records.append((rid, item_id, fields))
        try:
            status, payload, _headers = self.app.h_request_resume({}, {}, self.root)
            self.assertEqual(status, 200, payload)
            self.assertEqual(set(payload["resumed"]), {self.dead, self.broken})
            self.assertEqual(payload["count"], 2)
            kinds = {(c[0], c[2] if c[0] == "act" else c[1]) for c in calls}
            self.assertIn(("reclaim", self.dead), kinds)
            self.assertIn(("act", self.broken), kinds)
            self.assertTrue(any("возобновление" in str(c[2]) for c in calls if c[0] == "reclaim"))
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0][0], self.root)
            self.assertEqual(records[0][2].get("kind"), "resume")
            # повтор: карточки уже в очереди без ошибки разрыва — ничего не делаем
            status2, payload2, _headers = self.app.h_request_resume({}, {}, self.root)
            self.assertEqual(status2, 200)
            self.assertEqual(payload2["count"], 0)
            self.assertEqual(payload2["resumed"], [])
        finally:
            engine_write.card_reclaim, engine_write.act = orig_reclaim, orig_act
            delivery.record = orig_record

    def test_04_notify_and_startup_message(self):
        fake = Path(tempfile.mkdtemp(prefix="notify-w38-")) / "fake.jsonl"
        old_env = os.environ.get("TEAMROOM_NOTIFY_FAKE")
        os.environ["TEAMROOM_NOTIFY_FAKE"] = str(fake)
        settings_path = notify_mod.settings_path(self.cfg)
        state_path = notify_mod.state_path(self.cfg)
        backups = {p: (p.read_bytes() if p.exists() else None) for p in (settings_path, state_path)}
        try:
            if state_path.exists():
                state_path.unlink()
            notify_mod.save_settings(self.cfg, {"enabled": True})
            current = interrupted_mod.collect(self.cfg, self.room)["count"]
            res = interrupted_mod.notify_count(self.cfg, self.room, port=8777)
            self.assertEqual(res["count"], current)
            text = fake.read_text(encoding="utf-8") if fake.exists() else ""
            self.assertIn("Работа прервалась: %d" % current, text)
            # при старте — тот же расчёт; работу не запускает
            if state_path.exists():
                state_path.unlink()
            if fake.exists():
                fake.unlink()
            # карточка dead к этому моменту уже возвращена тестом 03; вернём «прерванной»
            self._sql("UPDATE tasks SET status='running', worker_pid=999999, "
                      "last_heartbeat_at=? WHERE id=?",
                      (int(time.time()) - 3600, self.dead))
            after = interrupted_mod.collect(self.cfg, self.room)["count"]
            startup = self.app.w38_startup_interrupted()
            self.assertGreaterEqual(int(startup.get("sent") or 0), 1)
            text2 = fake.read_text(encoding="utf-8") if fake.exists() else ""
            self.assertIn("Работа прервалась: %d" % after, text2)
            self.assertEqual(self.sa.card_status(self.dead), "running",
                             "уведомление не запускает работу")
        finally:
            if old_env is None:
                os.environ.pop("TEAMROOM_NOTIFY_FAKE", None)
            else:
                os.environ["TEAMROOM_NOTIFY_FAKE"] = old_env
            for path, old in backups.items():
                if old is None:
                    if path.exists():
                        path.unlink()
                else:
                    path.write_bytes(old)


    def test_05_watcher_tick_reports_interrupted(self):
        fake = Path(tempfile.mkdtemp(prefix="notify-w38w-")) / "fake.jsonl"
        old_env = os.environ.get("TEAMROOM_NOTIFY_FAKE")
        os.environ["TEAMROOM_NOTIFY_FAKE"] = str(fake)
        settings_path = notify_mod.settings_path(self.cfg)
        state_path = notify_mod.state_path(self.cfg)
        backups = {p: (p.read_bytes() if p.exists() else None) for p in (settings_path, state_path)}
        try:
            if state_path.exists():
                state_path.unlink()
            notify_mod.save_settings(self.cfg, {"enabled": True})
            self._sql("UPDATE tasks SET status='running', worker_pid=999999, "
                      "last_heartbeat_at=? WHERE id=?",
                      (int(time.time()) - 3600, self.dead))
            expected = interrupted_mod.collect(self.cfg, self.room)["count"]
            stats = self.app.watcher.tick_once()
            self.assertGreaterEqual(int(stats.get("interrupted") or 0), expected)
            text = fake.read_text(encoding="utf-8") if fake.exists() else ""
            self.assertIn("Работа прервалась: %d" % expected, text)
        finally:
            if old_env is None:
                os.environ.pop("TEAMROOM_NOTIFY_FAKE", None)
            else:
                os.environ["TEAMROOM_NOTIFY_FAKE"] = old_env
            for path, old in backups.items():
                if old is None:
                    if path.exists():
                        path.unlink()
                else:
                    path.write_bytes(old)


if __name__ == "__main__":
    unittest.main()
