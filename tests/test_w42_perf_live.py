# -*- coding: utf-8 -*-
"""Волна 42 (1.18.3): скорость /api/today на боевых объёмах.

Проверяется без сети и моделей:
* чтение состояния важности не переписывает ``importance.json`` (mtime и
  содержимое стабильны) → отпечаток read_cache не меняется между GET;
* ``question_gate.attach(persist=False)`` (путь бэклога/повторов) не пишет
  ``question_gate.json``, а обычное чтение детали не переписывает файл, если
  состояние не изменилось;
* ``approvals._read_allowlist`` кеширует разбор YAML по содержимому файла и
  видит правку конфига сразу;
* ``approvals._first_user_texts`` / ``_session_metas`` читают пачку сессий
  одним соединением и дают тот же результат, что и поштучное чтение;
* ``approvals._blocked_session_ids`` отсекает сессии без блокировок;
* отпечаток read_cache одинаков до и после чтения «Сегодня» без изменений данных.

    python -m unittest tests.test_w42_perf_live -v
"""
from __future__ import annotations

import copy
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.approvals as approvals          # noqa: E402
import server.importance as importance        # noqa: E402
import server.question_gate as question_gate  # noqa: E402
import server.questions as questions          # noqa: E402
import server.read_cache as read_cache        # noqa: E402

ROOM_ID = "cafe"
RID = "t_0000cafe"


class TempCfg:
    """Минимальный конфиг с временным data/hermes-home."""

    def __init__(self, base: Path):
        self.root = base
        self.data_dir = base / "data"
        self.state_dir = self.data_dir / "state"
        self.sandbox = True
        self.hermes_home = self.data_dir / "hermes-home"
        self.kanban_home = self.hermes_home
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.hermes_home.mkdir(parents=True, exist_ok=True)

    def kanban_db(self, board: str) -> Path:
        return self.kanban_home / "kanban" / "boards" / board / "kanban.db"


def _make_state_db(path: Path, sessions, messages) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    try:
        con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, started_at INTEGER, "
                    "ended_at INTEGER, last_activity_at INTEGER, message_count INTEGER, "
                    "tool_call_count INTEGER)")
        con.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "session_id TEXT, role TEXT, content TEXT, tool_calls TEXT, "
                    "tool_name TEXT, timestamp INTEGER, active INTEGER DEFAULT 1, "
                    "compacted INTEGER DEFAULT 0)")
        for row in sessions:
            con.execute("INSERT INTO sessions (id, started_at, ended_at, last_activity_at, "
                        "message_count, tool_call_count) VALUES (?, ?, ?, ?, ?, ?)", row)
        for row in messages:
            con.execute("INSERT INTO messages (session_id, role, content, tool_calls, "
                        "tool_name, timestamp) VALUES (?, ?, ?, ?, ?, ?)", row)
        con.commit()
    finally:
        con.close()


class ImportanceReadNoWriteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="w42-imp-"))
        self.cfg = TempCfg(self.tmp)
        self.room = {"id": ROOM_ID}
        self.detail = {"id": RID, "tree": [], "open_questions": [], "next_steps": [],
                       "decisions": [], "approvals": [], "limits": []}
        self.path = importance.state_path(self.cfg, ROOM_ID)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        old = {"requests": {RID: {"decisions": {}, "undone": {},
                                  "queue": {"at": 1700000000, "items": [],
                                            "signature": "", "card_id": "", "policy": ""}}},
               "events": {}, "version": 1, "updated_at": 1700000000}
        self.path.write_text(json.dumps(old, ensure_ascii=False, indent=2), encoding="utf-8")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_apply_policy_read_does_not_rewrite_state_file(self):
        before = self.path.read_bytes()
        mtime = self.path.stat().st_mtime_ns
        time.sleep(0.02)
        importance.apply_policy(self.cfg, self.room, RID, copy.deepcopy(self.detail))
        importance.apply_policy(self.cfg, self.room, RID, copy.deepcopy(self.detail))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.path.stat().st_mtime_ns, mtime)

    def test_fingerprint_stable_across_importance_reads(self):
        fp1 = read_cache.fingerprint(self.cfg, self.room, [{"root_id": RID}], "team")
        importance.apply_policy(self.cfg, self.room, RID, copy.deepcopy(self.detail))
        fp2 = read_cache.fingerprint(self.cfg, self.room, [{"root_id": RID}], "team")
        self.assertEqual(fp1, fp2)


class QuestionGateReadNoWriteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="w42-qg-"))
        self.cfg = TempCfg(self.tmp)
        self.detail = {
            "id": RID,
            "open_questions": [{
                "id": "q_1",
                "text": "Какой срок поставки выбрать для первой партии товара?",
                "why": "От срока зависит планирование запуска и закупки упаковки.",
                "blocking": True,
                "source": "card",
                "asked_at": 1700000000,
                "options": [{"id": "a", "label": "30 дней", "recommended": True,
                             "consequence": "успеваем к сезону"}],
            }],
            "tree": [],
        }
        self.path = question_gate.state_path(self.cfg, ROOM_ID)
        question_gate._ATTACH_CACHE.clear()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_persist_false_does_not_create_state(self):
        detail = copy.deepcopy(self.detail)
        question_gate.attach(detail, room_id=ROOM_ID, cfg=self.cfg, stored={}, persist=False)
        self.assertFalse(self.path.exists(), "чтение бэклога записало question_gate.json")

    def test_repeat_attach_does_not_rewrite_state(self):
        detail = copy.deepcopy(self.detail)
        question_gate.attach(detail, room_id=ROOM_ID, cfg=self.cfg, stored={})
        self.assertTrue(self.path.exists())
        before = self.path.read_bytes()
        mtime = self.path.stat().st_mtime_ns
        time.sleep(0.02)
        question_gate.attach(copy.deepcopy(self.detail), room_id=ROOM_ID, cfg=self.cfg, stored={})
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.path.stat().st_mtime_ns, mtime)


class ApprovalsReadCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="w42-ap-"))
        self.cfg = TempCfg(self.tmp)
        self.db = self.cfg.hermes_home / "profiles" / "p1" / "state.db"
        _make_state_db(
            self.db,
            [("s1", 100, 200, 150, 10, 2), ("s2", 300, 400, 350, 20, 3),
             ("s3", 500, 600, 550, 30, 4)],
            [( "s1", "user", "сделай t_0000cafe", None, None, 101),
             ("s1", "assistant", "", "[]", None, 102),
             ("s1", "tool", json.dumps({"error": "BLOCKED: Command flagged as dangerous "
                                                  "(script execution via heredoc)"}),
              None, "terminal", 103),
             ("s2", "user", "просто болтовня", None, None, 301),
             ("s2", "tool", json.dumps({"output": "blocked_page_recovery skill"}),
              None, "terminal", 302),
             ("s3", "user", "t_other", None, None, 501)],
        )
        approvals.reset_cache()

    def tearDown(self):
        approvals.reset_cache()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_allowlist_yaml_parsed_once_per_content(self):
        cfg_path = approvals.config_path(self.cfg, "p1")
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text("command_allowlist:\n  - 'script execution via heredoc'\n",
                            encoding="utf-8")
        import yaml
        real = yaml.safe_load
        with mock.patch.object(yaml, "safe_load", side_effect=real) as parser:
            first = approvals._read_allowlist(self.cfg, "p1")
            second = approvals._read_allowlist(self.cfg, "p1")
        self.assertEqual(first, ["script execution via heredoc"])
        self.assertEqual(second, first)
        self.assertEqual(parser.call_count, 1)
        # правка конфига видна сразу (ключ кеша — содержимое, не mtime)
        cfg_path.write_text("command_allowlist:\n  - 'recursive delete'\n", encoding="utf-8")
        self.assertEqual(approvals._read_allowlist(self.cfg, "p1"), ["recursive delete"])

    def test_first_user_texts_batch_same_as_single_and_one_connection(self):
        real_connect = approvals._connect_state
        calls = {"n": 0}

        def counted(cfg, profile):
            calls["n"] += 1
            return real_connect(cfg, profile)

        with mock.patch.object(approvals, "_connect_state", side_effect=counted):
            got = approvals._first_user_texts(self.cfg, "p1", ["s1", "s2", "s3"])
        self.assertEqual(got["s1"], "сделай t_0000cafe")
        self.assertEqual(got["s2"], "просто болтовня")
        self.assertEqual(got["s3"], "t_other")
        self.assertEqual(calls["n"], 1, "пачка сессий прочитана не одним соединением")

    def test_session_metas_batch_same_as_single_and_one_connection(self):
        real_connect = approvals._connect_state
        calls = {"n": 0}

        def counted(cfg, profile):
            calls["n"] += 1
            return real_connect(cfg, profile)

        with mock.patch.object(approvals, "_connect_state", side_effect=counted):
            metas = approvals._session_metas(self.cfg, "p1", ["s1", "s2", "s3"])
        self.assertEqual(metas["s1"]["messages"], 10)
        self.assertEqual(metas["s1"]["tools"], 2)
        self.assertEqual(metas["s3"]["ended_at"], 600)
        self.assertEqual(calls["n"], 1)

    def test_blocked_session_ids_skips_sessions_without_real_blocks(self):
        got = approvals._blocked_session_ids(self.cfg, "p1", ["s1", "s2", "s3"])
        self.assertEqual(set(got), {"s1"})


if __name__ == "__main__":
    unittest.main()
