# -*- coding: utf-8 -*-
"""1.15.3: готовность исполнителей (навыки) и честная причина падения карточки.

Нейтральные фикстуры (cafe / laundry / freight). Проверяется:

* поиск навыка в каталоге профиля Hermes (только чтение, глубина ≤3,
  ``default`` — ``<дом>/skills``): без навыка ``readiness`` fail, с навыком ok;
* классификация хвоста журнала воркера: ``ValueError: kanban_skills_unavailable``
  → «у исполнителя нет нужного навыка», другой traceback → последняя строка
  исключения без секретов;
* ``GET /api/team/capabilities`` отдаёт ``readiness {ok, missing}``;
* у карточки, остановившейся серией падений, в ``blocked_waiting`` появляется
  пункт «Исполнитель не запускается» с двумя кнопками вместо «Да/Сделано»;
* «Да/Сделано» (``unblock``) и ``retry`` не снимают паузу, пока навык не на
  месте; «Повторить после исправления» отказывает 409, пока причина есть, и
  перезапускает после того, как навык скопирован.

    python -m unittest tests.test_w38_readiness -v
"""
from __future__ import annotations

import contextlib
import dataclasses
import json
import subprocess as real_subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.app as app_mod                 # noqa: E402
import server.engine_cli as engine_cli       # noqa: E402
import server.engine_write as ew             # noqa: E402
import server.executor_health as health      # noqa: E402
import server.registry as registry           # noqa: E402
import server.team_capabilities as caps      # noqa: E402
from server.http_util import ApiError        # noqa: E402
from tests.helpers import Sandbox, SimAgents  # noqa: E402

ROOM = "cafe"


def _write_skill(folder: Path, name: str, frontmatter: bool = False) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    if frontmatter:
        (folder / "SKILL.md").write_text(
            "---\nname: %s\ndescription: Проверка\n---\n\nТекст навыка.\n" % name,
            encoding="utf-8")
    else:
        (folder / "SKILL.md").write_text(
            "---\nname: %s\ndescription: Проверка\n---\n\nТекст навыка.\n" % name,
            encoding="utf-8")


def _profile(home: Path, name: str) -> Path:
    folder = home / "profiles" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.yaml").write_text(
        "model:\n  provider: ollama-cloud\n  default: cafe-model\n", encoding="utf-8")
    (folder / "profile.yaml").write_text(
        "title: %s\nkind: worker\ndescription: Участник %s\n" % (name, name),
        encoding="utf-8")
    return folder


class SkillScanTests(unittest.TestCase):
    """Проверка навыков чтением каталога профиля (без записи в Hermes)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="w38read-")
        self.home = Path(self.tmp) / "hermes"
        self.home.mkdir(parents=True, exist_ok=True)
        self.cfg = SimpleNamespace(hermes_home=self.home, data_dir=Path(self.tmp) / "data")
        self.worker = _profile(self.home, "freight-courier")

    def test_missing_skill_fails_with_warning_and_hint(self):
        item = caps.skill_readiness(self.cfg, "freight-courier")
        self.assertFalse(item["ok"])
        self.assertEqual(item["missing"], ["sdlc-review"])
        self.assertIn("нет навыка sdlc-review: карточки на проверке будут валиться",
                      item["message"])
        self.assertIn("profiles/freight-courier/skills/devops/", item["how_to_fix"])

    def test_skill_found_at_depth_two_and_three(self):
        _write_skill(self.worker / "skills" / "devops" / "sdlc-review", "sdlc-review")
        self.assertTrue(caps.skill_readiness(self.cfg, "freight-courier")["ok"])
        # глубина 3: skills/a/b/sdlc-review
        deep = _profile(self.home, "laundry-ops")
        _write_skill(deep / "skills" / "a" / "b" / "sdlc-review", "sdlc-review")
        self.assertTrue(caps.skill_present(self.cfg, "laundry-ops", "sdlc-review"))
        # глубина 4: уже не считается
        too_deep = _profile(self.home, "cafe-baker")
        _write_skill(too_deep / "skills" / "a" / "b" / "c" / "sdlc-review", "sdlc-review")
        self.assertFalse(caps.skill_present(self.cfg, "cafe-baker", "sdlc-review"))

    def test_directory_without_skill_md_does_not_count(self):
        folder = self.worker / "skills" / "devops" / "sdlc-review"
        folder.mkdir(parents=True, exist_ok=True)
        self.assertFalse(caps.skill_present(self.cfg, "freight-courier", "sdlc-review"))
        _write_skill(folder, "sdlc-review")
        self.assertTrue(caps.skill_present(self.cfg, "freight-courier", "sdlc-review"))

    def test_default_profile_uses_home_skills(self):
        self.assertFalse(caps.skill_present(self.cfg, "default", "sdlc-review"))
        _write_skill(self.home / "skills" / "devops" / "sdlc-review", "sdlc-review")
        self.assertTrue(caps.skill_present(self.cfg, "default", "sdlc-review"))
        self.assertTrue(caps.skill_readiness(self.cfg, "default")["ok"])

    def test_card_skills_are_required_too(self):
        _write_skill(self.worker / "skills" / "devops" / "sdlc-review", "sdlc-review")
        item = caps.skill_readiness(self.cfg, "freight-courier", ["cafe-menu"])
        self.assertFalse(item["ok"])
        self.assertEqual(item["missing"], ["cafe-menu"])
        self.assertIn("нет навыка cafe-menu", item["message"])
        _write_skill(self.worker / "skills" / "other-name", "cafe-menu", frontmatter=True)
        self.assertTrue(caps.skill_present(self.cfg, "freight-courier", "cafe-menu"))
        self.assertTrue(caps.skill_readiness(self.cfg, "freight-courier", ["cafe-menu"])["ok"])

    def test_capabilities_expose_readiness_field(self):
        data = caps.capabilities(self.cfg)
        member = next(m for m in data["members"] if m["profile"] == "freight-courier")
        self.assertIn("readiness", member)
        self.assertFalse(member["readiness"]["ok"])
        _write_skill(self.worker / "skills" / "devops" / "sdlc-review", "sdlc-review")
        data = caps.capabilities(self.cfg)
        member = next(m for m in data["members"] if m["profile"] == "freight-courier")
        self.assertTrue(member["readiness"]["ok"])
        self.assertEqual(member["readiness"]["missing"], [])


class TracebackClassifyTests(unittest.TestCase):
    """Классификация хвоста managed-worker.log (без секретов)."""

    def test_kanban_skills_unavailable(self):
        text = ("[pid 12228] managed worker failed\r\n"
                "[pid 12228] Traceback (most recent call last):\r\n"
                "[pid 12228]   File \"gateway/session_kanban.py\", line 440, in _run_task_turns\r\n"
                "[pid 12228] ValueError: kanban_skills_unavailable\r\n")
        got = health.classify_log_tail(text)
        self.assertEqual(got["kind"], "missing_skill")
        self.assertEqual(got["reason"], "у исполнителя нет нужного навыка")

    def test_other_traceback_gives_last_exception_line(self):
        text = ("Traceback (most recent call last):\n"
                "  File \"worker.py\", line 10, in main\n"
                "    run()\n"
                "  File \"worker.py\", line 4, in run\n"
                "    raise RuntimeError('склад не найден')\n"
                "RuntimeError: склад не найден\n")
        got = health.classify_log_tail(text)
        self.assertEqual(got["kind"], "exception")
        self.assertIn("RuntimeError: склад не найден", got["reason"])

    def test_secrets_are_masked(self):
        text = ("Traceback (most recent call last):\n"
                "  File \"worker.py\", line 1, in main\n"
                "RuntimeError: failed api_key=sk-abcdef1234567890 Bearer abcdefghijklmnopqrstuvwxyz\n")
        got = health.classify_log_tail(text)
        self.assertEqual(got["kind"], "exception")
        self.assertNotIn("sk-abcdef1234567890", got["reason"])
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz", got["reason"])
        self.assertIn("RuntimeError", got["reason"])

    def test_no_traceback_is_unknown(self):
        got = health.classify_log_tail("[pid 1] started\n[pid 1] done\n")
        self.assertEqual(got["kind"], "unknown")
        self.assertTrue(got["reason"])

    def test_diagnose_log_reads_only_tail_of_profile_log(self):
        tmp = Path(tempfile.mkdtemp(prefix="w38log-"))
        home = tmp / "hermes"
        folder = _profile(home, "freight-courier")
        logs = folder / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "managed-worker.log").write_text(
            "Traceback (most recent call last):\n"
            "  File \"x.py\", line 1, in f\n"
            "ValueError: kanban_skills_unavailable\n", encoding="utf-8")
        cfg = SimpleNamespace(hermes_home=home)
        got = health.diagnose_log(cfg, "freight-courier")
        self.assertEqual(got["kind"], "missing_skill")
        self.assertTrue(got["found"])

    def test_failure_evidence_counts_crashes_in_a_row(self):
        task = {"max_retries": None, "consecutive_failures": 0, "last_failure_error": ""}
        one = [{"outcome": "crashed"}]
        two = [{"outcome": "crashed"}, {"outcome": "crashed"}]
        after_ok = [{"outcome": "crashed"}, {"outcome": "completed"}, {"outcome": "crashed"}]
        self.assertFalse(health.failure_evidence(task, one)[0])
        self.assertTrue(health.failure_evidence(task, two)[0])
        self.assertFalse(health.failure_evidence(task, after_ok)[0])
        self.assertTrue(health.failure_evidence(task, [], gave_up_count=2)[0])


class _CliShim:
    """Подмена subprocess: записываем argv и ничего не запускаем."""

    def __init__(self):
        self.calls = []
        self._real = real_subprocess

    def __getattr__(self, name):
        return getattr(self._real, name)

    def run(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        return real_subprocess.CompletedProcess(argv, 0, "", "")


class CrashItemSandboxTests(unittest.TestCase):
    """Карточка с серией падений: честный пункт, запрет «Да/Сделано», повтор."""

    @classmethod
    def setUpClass(cls):
        cls._stack = contextlib.ExitStack()
        cls.sb = cls._stack.enter_context(Sandbox())
        cls.cfg = cls.sb.cfg
        cls.shim = _CliShim()
        cls._real_sub = engine_cli.subprocess
        engine_cli.subprocess = cls.shim
        ew.subprocess = cls.shim
        cls.app = app_mod.App(cls.cfg, port=0)
        cls.app.call("rooms", "seed_defaults", ((cls.cfg,), {}))
        cls.sa = SimAgents(cls.sb)
        cls._profile_seq = 0

    @classmethod
    def tearDownClass(cls):
        engine_cli.subprocess = cls._real_sub
        try:
            del ew.subprocess
        except AttributeError:
            pass
        cls._stack.close()

    def setUp(self):
        self.shim.calls.clear()
        # Свой профиль без навыка на каждый тест (тесты не влияют друг на друга).
        CrashItemSandboxTests._profile_seq += 1
        self.flaky = "freight-courier-%d" % CrashItemSandboxTests._profile_seq
        _profile(Path(self.cfg.hermes_home), self.flaky)
        self.root = self.sa.card("Собрать меню кофейни", "team-director", status="running",
                                 tenant="room:cafe", created_by="Комната команды")
        self.rec = {"root_id": self.root, "title": "Собрать меню кофейни",
                    "text": "Собрать меню", "created_at": 1793000000, "kind": "root",
                    "extra_cards": [], "critic": False, "answers": {}}
        registry.add_request(self.cfg, ROOM, self.rec)
        self.card = self.sa.card("1.1 Рецептура кофе", self.flaky, status="todo",
                                 tenant="room:cafe", parent=self.root,
                                 created_by="team-director")
        now = int(time.time())
        con = self.sa.connect()
        try:
            con.execute("UPDATE tasks SET status='blocked', block_kind='needs_input', "
                        "consecutive_failures=2, last_failure_error=? WHERE id=?",
                        ("ValueError: kanban_skills_unavailable", self.card))
            for index in range(2):
                con.execute(
                    "INSERT INTO task_runs (task_id, profile, status, outcome, started_at, "
                    "ended_at, error) VALUES (?,?,?,?,?,?,?)",
                    (self.card, self.flaky, "crashed", "crashed", now - 10 + index,
                     now - 9 + index, "ValueError: kanban_skills_unavailable"))
            con.execute(
                "INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?,?,?,?)",
                (self.card, "gave_up",
                 json.dumps({"failures": 2, "effective_limit": 2,
                             "error": "ValueError: kanban_skills_unavailable"}),
                 now))
            con.commit()
        finally:
            con.close()
        logs = Path(self.cfg.hermes_home) / "profiles" / self.flaky / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "managed-worker.log").write_text(
            "[pid 1] managed worker failed\n"
            "Traceback (most recent call last):\n"
            "  File \"gateway/session_kanban.py\", line 440, in _run_task_turns\n"
            "ValueError: kanban_skills_unavailable\n", encoding="utf-8")

    def _detail(self):
        status, detail, _headers = self.app.h_request_get({}, {}, self.root)
        self.assertEqual(status, 200)
        return detail

    def _act(self, body):
        try:
            return self.app.h_request_actions({}, body, self.root)
        except ApiError as exc:
            payload = {"message": getattr(exc, "message", "") or str(exc)}
            if isinstance(getattr(exc, "detail", None), dict):
                payload.update(exc.detail)
            return exc.status, payload, {}

    def test_blocked_item_has_reason_and_two_buttons(self):
        detail = self._detail()
        item = next((x for x in detail["blocked_waiting"] if x.get("card_id") == self.card), None)
        self.assertIsNotNone(item)
        self.assertTrue(item.get("executor_not_starting"))
        self.assertEqual(item["title"], "Исполнитель не запускается")
        self.assertEqual(item["reason_kind"], "missing_skill")
        self.assertEqual(item["reason"], "у исполнителя нет нужного навыка")
        self.assertFalse(item["done_button"])
        self.assertIn("reassign", item["actions"])
        self.assertIn("retry_after_fix", item["actions"])
        self.assertIn("sdlc-review", item["readiness"]["missing"])
        node = next(n for n in detail["tree"] if n.get("id") == self.card)
        self.assertEqual([a["id"] for a in node["actions"]],
                         ["reassign", "retry_after_fix"])
        self.assertFalse(detail["executor_readiness"][self.flaky]["ok"])

    def test_unblock_and_retry_are_refused_while_skill_missing(self):
        status, payload, _h = self._act({"action": "unblock", "task_id": self.card})
        self.assertEqual(status, 409)
        self.assertIn("не запускается", str(payload))
        self.assertEqual([], [c for c in self.shim.calls if "unblock" in c])
        status, payload, _h = self._act({"action": "retry", "task_id": self.card})
        self.assertEqual(status, 409)
        status, payload, _h = self._act({"action": "retry_after_fix", "task_id": self.card})
        self.assertEqual(status, 409)
        self.assertIn("нет нужного навыка", str(payload))
        self.assertEqual([], [c for c in self.shim.calls if "unblock" in c])

    def test_retry_after_fix_restarts_when_skill_copied(self):
        _write_skill(Path(self.cfg.hermes_home) / "profiles" / self.flaky / "skills"
                     / "devops" / "sdlc-review", "sdlc-review")
        detail = self._detail()
        self.assertTrue(detail["executor_readiness"][self.flaky]["ok"])
        status, payload, _h = self._act({"action": "retry_after_fix", "task_id": self.card})
        self.assertEqual(status, 200)
        self.assertTrue(payload.get("ok"))
        self.assertEqual(payload.get("action"), "retry_after_fix")
        self.assertTrue(any("unblock" in call for call in self.shim.calls))

    def test_reassign_to_unready_profile_is_refused_and_to_ready_works(self):
        unready = "laundry-owner"
        _profile(Path(self.cfg.hermes_home), unready)
        with self.assertRaises(ew.EngineWriteError) as caught:
            ew.act(self.cfg, "team", self.root, "reassign", task_id=self.card, profile=unready)
        self.assertEqual(caught.exception.code, "conflict")
        self.assertIn("не готов", caught.exception.message_ru)
        # Передать готовому участнику комнаты (у профилей песочницы навык на месте).
        room = self.app._room(ROOM)
        ready = next((str(m.get("profile")) for m in room.get("members") or []
                      if isinstance(m, dict) and m.get("profile") != "team-director"), "")
        self.assertTrue(ready)
        status, payload, _h = self._act({"action": "reassign", "task_id": self.card,
                                         "profile": ready})
        self.assertEqual(status, 200)
        self.assertTrue(any("assign" in call for call in self.shim.calls))
        self.assertTrue(any("unblock" in call for call in self.shim.calls))


if __name__ == "__main__":
    unittest.main()
