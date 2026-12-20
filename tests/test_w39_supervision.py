# -*- coding: utf-8 -*-
"""1.16.0: надзор руководителя — диагноз причины, самолечение, эскалация.

Нейтральные фикстуры (cafe / laundry / freight), всё во временной папке
песочницы. Проверяется детерминированно, без вызовов LLM и без записи в
реальные профили Hermes (копирование навыка — только в ТЕМПОРАРНЫЙ профиль
внутри песочницы, через подменённый корень профилей).

    python -m unittest tests.test_w39_supervision -v
"""
from __future__ import annotations

import contextlib
import json
import subprocess as real_subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.app as app_mod             # noqa: E402
import server.engine_cli as engine_cli   # noqa: E402
import server.engine_write as ew         # noqa: E402
import server.executor_health as health  # noqa: E402
import server.registry as registry       # noqa: E402
import server.supervision as sup         # noqa: E402
from tests.helpers import Sandbox, SimAgents  # noqa: E402

ROOM = "cafe"


class _CliShim:
    """Подмена subprocess: записывает argv и ничего не запускает."""

    def __init__(self):
        self.calls = []
        self._real = real_subprocess
        self.next_id = 1

    def __getattr__(self, name):
        return getattr(self._real, name)

    def run(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        stdout = ""
        if "create" in argv:
            self.next_id += 1
            stdout = json.dumps({"id": "t_sup%04d" % self.next_id}, ensure_ascii=False)
        return real_subprocess.CompletedProcess(argv, 0, stdout, "")

    def creates(self):
        return [c for c in self.calls if "create" in c]


def _write_skill(folder: Path, name: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        "---\nname: %s\ndescription: Проверка\n---\n\nТекст навыка.\n" % name,
        encoding="utf-8")


def _profile(home: Path, name: str, skill: bool = True) -> Path:
    folder = home / "profiles" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.yaml").write_text(
        "model:\n  provider: ollama-cloud\n  default: cafe-model\n", encoding="utf-8")
    (folder / "profile.yaml").write_text(
        "title: %s\nkind: worker\ndescription: Участник %s\n" % (name, name),
        encoding="utf-8")
    if skill:
        _write_skill(folder / "skills" / "devops" / "sdlc-review", "sdlc-review")
    return folder


class SupervisionBase(unittest.TestCase):
    """Песочница: приложение, доска, подмена CLI (без реальных агентов)."""

    seq = 0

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
        cls.room = cls.app._room(ROOM)
        cls.seq = 0
        # Bundled-набор навыков во временном доме Hermes песочницы.
        _write_skill(Path(cls.cfg.hermes_home) / "hermes-agent" / "skills" / "devops"
                     / "sdlc-review", "sdlc-review")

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
        SupervisionBase.seq += 1
        self.now = int(time.time())
        # Изоляция: у каждого теста своя комната-песочница в реестре (без чужих корней).
        base = sup.state_dir(self.cfg, ROOM)
        for name in ("requests.json", "supervision.json"):
            path = base / name
            if path.exists():
                try:
                    path.unlink()
                except OSError:
                    pass

    def _root(self, status="running", tenant="room:cafe"):
        """Новый корень комнаты (реестр + карточка)."""
        SupervisionBase.seq += 1
        title = "Собрать меню кофейни %d" % SupervisionBase.seq
        root = self.sa.card(title, "team-director", status=status, tenant=tenant,
                            created_by="Комната команды")
        rec = {"root_id": root, "title": title, "text": "Собрать меню",
               "created_at": 1793000000 + SupervisionBase.seq, "kind": "root",
               "extra_cards": [], "critic": False, "answers": {}}
        registry.add_request(self.cfg, ROOM, rec)
        return root, rec

    def _tick(self, now=None):
        return sup.tick(self.cfg, self.room, now=self.now if now is None else now)

    def _detail(self, root):
        status, detail, _headers = self.app.h_request_get({}, {}, root)
        self.assertEqual(status, 200)
        return detail

    def _state(self, root):
        data = sup.load_state(self.cfg, self.room)
        return (data.get("roots") or {}).get(root) or {}


class DiagnosisHealTests(SupervisionBase):
    """Профиль без навыка: диагноз + копирование в ТЕМПОРАРНЫЙ профиль."""

    def test_profile_without_skill_healed_by_copying_into_temp_profile(self):
        name = "freight-courier-w39"
        home = Path(self.cfg.hermes_home)
        _profile(home, name, skill=False)          # временный профиль внутри песочницы
        root, _rec = self._root()
        card = self.sa.card("1.1 Рецептура кофе", name, status="blocked",
                            tenant="room:cafe", parent=root, created_by="team-director")
        con = self.sa.connect()
        try:
            con.execute("UPDATE tasks SET block_kind='needs_input', consecutive_failures=2, "
                        "last_failure_error=? WHERE id=?",
                        ("ValueError: kanban_skills_unavailable", card))
            for index in range(2):
                con.execute(
                    "INSERT INTO task_runs (task_id, profile, status, outcome, started_at, "
                    "ended_at, error) VALUES (?,?,?,?,?,?,?)",
                    (card, name, "crashed", "crashed", self.now - 20 + index,
                     self.now - 19 + index, "ValueError: kanban_skills_unavailable"))
            con.execute("INSERT INTO task_events (task_id, kind, payload, created_at) "
                        "VALUES (?,?,?,?)",
                        (card, "gave_up", json.dumps({"failures": 2}), self.now))
            con.commit()
        finally:
            con.close()
        logs = home / "profiles" / name / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "managed-worker.log").write_text(
            "[pid 1] managed worker failed\nTraceback (most recent call last):\n"
            "  File \"gateway/session_kanban.py\", line 440, in _run_task_turns\n"
            "ValueError: kanban_skills_unavailable\n", encoding="utf-8")
        # Профиль не готов до надзора (навык только в bundled-наборе).
        self.assertFalse(health.caps_mod.skill_present(self.cfg, name, "sdlc-review"))

        res = self._tick()
        self.assertGreaterEqual(int(res.get("healed") or 0), 1, res)
        # Копия появилась в ТЕМПОРАРНОМ профиле, а не в реальном Hermes.
        target = home / "profiles" / name / "skills" / "devops" / "sdlc-review"
        self.assertTrue((target / "SKILL.md").is_file())
        self.assertTrue(health.caps_mod.skill_present(self.cfg, name, "sdlc-review"))
        state = self._state(root)
        self.assertEqual(state["items"][0]["cause"], "missing_skill")
        self.assertEqual(state["items"][0]["action"], "copy_skill")
        heals = sup.load_state(self.cfg, self.room)["heals"]
        self.assertTrue(any(h.get("skill") == "sdlc-review" and h.get("rollback")
                            and str(target) in str(h.get("dst")) for h in heals))
        # Штатный перезапуск через CLI (unblock/promote), а не SQL.
        self.assertTrue(any("unblock" in c or "promote" in c for c in self.shim.calls))
        # Подробности: блок надзора в детали.
        detail = self._detail(root)
        block = detail.get("supervision") or {}
        self.assertTrue(block.get("active"))
        self.assertEqual(block.get("badge"), "надзор работает")
        self.assertEqual(block["items"][0]["cause_label"], "нет навыка")

    def test_heal_does_not_overwrite_existing_skill_directory(self):
        name = "laundry-ops-w39"
        home = Path(self.cfg.hermes_home)
        folder = home / "profiles" / name / "skills" / "devops" / "sdlc-review"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "ЗАМЕТКА.txt").write_text("Свой каталог, не трогать.\n", encoding="utf-8")
        out = sup.heal_missing_skill(self.cfg, name, ["sdlc-review"], now=self.now)
        self.assertFalse(any(row.get("copied") for row in out))
        self.assertIn("не перезаписываем", out[0]["reason"])
        self.assertFalse((folder / "SKILL.md").exists())
        self.assertIn("Свой каталог", (folder / "ЗАМЕТКА.txt").read_text(encoding="utf-8"))

    def test_diagnosis_classes(self):
        cases = [
            ("ValueError: kanban_skills_unavailable", "missing_skill"),
            ("HTTP 429 Too Many Requests: rate limit", "provider_limit"),
            ("Billing or credits exhausted (402)", "provider_limit"),
            ("Connection refused http://127.0.0.1:8090/api/generate", "local_model_down"),
            ("Permission denied: blocked by policy", "permission"),
            ("getaddrinfo failed: no such host api.example.test", "no_channel"),
            ("worker_lost: EOFError", "worker_died"),
        ]
        cfg = self.cfg
        for text, expected in cases:
            got = health._cause_from_text(text)[0]
            self.assertEqual(got, expected, text)
        self.assertEqual(health._cause_from_text("Connection refused http://127.0.0.1:8090")[1], "8090")
        diag = health.classify_cause(self.cfg, "team-director", task={"status": "running"},
                                     runs=[{"outcome": "crashed"}], log_info={})
        self.assertEqual(diag["cause"], "worker_died")


class EscalationTests(SupervisionBase):
    """Падение без причины → карточка руководителю; 3 попытки → одна карточка."""

    def _failed_card(self, root, profile="team-director", error="", status="failed"):
        card = self.sa.card("2.1 Сверстать прайс", profile, status=status,
                            tenant="room:cafe", parent=root, created_by="team-director")
        con = self.sa.connect()
        try:
            con.execute("UPDATE tasks SET consecutive_failures=1, last_failure_error=? WHERE id=?",
                        (error, card))
            con.execute(
                "INSERT INTO task_runs (task_id, profile, status, outcome, started_at, ended_at, error) "
                "VALUES (?,?,?,?,?,?,?)",
                (card, profile, "crashed" if not error else "failed",
                 "crashed" if not error else "failed", self.now - 5, self.now - 4, error or None))
            con.commit()
        finally:
            con.close()
        return card

    def test_crash_without_reason_creates_one_leader_card(self):
        root, _rec = self._root()
        card = self._failed_card(root)
        res = self._tick()
        self.assertGreaterEqual(int(res.get("escalated") or 0), 1, res)
        creates = self.shim.creates()
        self.assertEqual(len(creates), 1, creates)
        joined = " ".join(creates[0])
        self.assertIn("Разобрать остановку", joined)
        state = self._state(root)
        item = state["items"][0]
        self.assertEqual(item["cause"], "worker_died")
        self.assertEqual(item["action"], "escalate")
        self.assertTrue(item.get("card"))
        # Повторный тик в пределах 2 часов вторую карточку не создаёт.
        self._tick(self.now + 120)
        self._tick(self.now + 600)
        self.assertEqual(len(self.shim.creates()), 1)

    def test_three_attempts_then_single_leader_card(self):
        root, _rec = self._root()
        self._failed_card(root, error="RuntimeError: склад не найден")
        # 3 попытки штатного перезапуска.
        for step in range(3):
            self._tick(self.now + step * 120)
            self.assertEqual(len(self.shim.creates()), 0, "карточка раньше 3 попыток")
        state = self._state(root)
        self.assertEqual(state["attempts"][list(state["attempts"])[0]]["attempts"], 3)
        # Четвёртый тик — одна карточка руководителю («вопрос» руководителю один раз).
        self._tick(self.now + 3 * 120)
        self.assertEqual(len(self.shim.creates()), 1)
        self.assertIn("Разобрать остановку", " ".join(self.shim.creates()[0]))
        detail = self._detail(root)
        self.assertEqual(detail["supervision"]["items"][0]["action"], "escalate")
        self.assertTrue(detail["supervision"]["items"][0].get("card"))
        # Дальше — тишина, дублей нет.
        self._tick(self.now + 4 * 120)
        self._tick(self.now + 5 * 120)
        self.assertEqual(len(self.shim.creates()), 1)
        detail2 = self._detail(root)
        self.assertEqual(detail2["supervision"]["items"][0]["action"], "wait")
        self.assertIn("уже отправлена", detail2["supervision"]["items"][0]["waiting"])
        # Владельцу служебный вопрос не показывается.
        self.assertFalse(any(x.get("card_id") == self._state(root)["items"][0]["card_id"]
                             for x in detail2.get("blocked_waiting") or []))

    def test_provider_limit_429_pauses_with_timer_not_loop(self):
        root, _rec = self._root()
        card = self._failed_card(root, error="HTTP 429 rate limit exceeded")
        res = self._tick()
        self.assertEqual(int(res.get("paused") or 0), 1, res)
        state = self._state(root)
        item = state["items"][0]
        self.assertEqual(item["cause"], "provider_limit")
        self.assertEqual(item["action"], "pause")
        pause = state["pauses"][card]
        self.assertGreater(pause["until"], self.now)
        # Ни перезапуска, ни карточки руководителю на первом тике.
        self.assertFalse(any("unblock" in c or "reclaim" in c for c in self.shim.calls))
        self.assertEqual(len(self.shim.creates()), 0)
        # Пока таймер идёт — пауза, действий нет.
        self._tick(self.now + 60)
        self.assertEqual(len(self.shim.creates()), 0)
        self.assertFalse(any("unblock" in c or "reclaim" in c for c in self.shim.calls))

    def test_local_model_and_permission_go_to_leader_without_retry(self):
        root, _rec = self._root()
        self._failed_card(root, error="Connection refused http://127.0.0.1:8090/api/generate",
                          status="blocked")
        res = self._tick()
        self.assertGreaterEqual(int(res.get("escalated") or 0), 1)
        state = self._state(root)
        self.assertEqual(state["items"][0]["cause"], "local_model_down")
        self.assertIn("8090", state["items"][0]["reason"])
        self.assertFalse(any("unblock" in c for c in self.shim.calls))


class WorkerAndCriticTests(SupervisionBase):
    """Зависший воркер → reclaim; критик не отработал → пинок; закрытая — молчит."""

    def test_stale_worker_reclaimed(self):
        root, _rec = self._root()
        card = self.sa.card("3.1 Проверить поставщика", "team-director", status="running",
                            tenant="room:cafe", parent=root, created_by="team-director")
        con = self.sa.connect()
        try:
            con.execute("UPDATE tasks SET worker_pid=?, last_heartbeat_at=?, started_at=? WHERE id=?",
                        (999999, self.now - 3600, self.now - 3600, card))
            con.execute("INSERT INTO task_runs (task_id, profile, status, started_at) "
                        "VALUES (?,?,?,?)", (card, "team-director", "running", self.now - 3600))
            con.commit()
        finally:
            con.close()
        res = self._tick()
        self.assertGreaterEqual(int(res.get("healed") or 0), 1, res)
        state = self._state(root)
        item = state["items"][0]
        self.assertEqual(item["cause"], "stale_claim")
        self.assertEqual(item["action"], "reclaim")
        self.assertTrue(any("reclaim" in c for c in self.shim.calls))
        self.assertEqual(len(self.shim.creates()), 0)

    def test_critic_did_not_work_gets_nudge(self):
        root, _rec = self._root()
        card = self.sa.card("Критика ответа (раунд 1)", "team-critic", status="blocked",
                            tenant="room:cafe", parent=root, created_by="team-director")
        con = self.sa.connect()
        try:
            con.execute("UPDATE tasks SET block_kind='needs_input', consecutive_failures=1, "
                        "last_failure_error=? WHERE id=?",
                        ("RuntimeError: связь оборвалась", card))
            con.execute("INSERT INTO task_runs (task_id, profile, status, outcome, started_at, "
                        "ended_at, error) VALUES (?,?,?,?,?,?,?)",
                        (card, "team-critic", "failed", "failed", self.now - 5, self.now - 4,
                         "RuntimeError: связь оборвалась"))
            con.commit()
        finally:
            con.close()
        res = self._tick()
        self.assertGreaterEqual(int(res.get("healed") or 0), 1, res)
        state = self._state(root)
        item = state["items"][0]
        self.assertEqual(item["cause"], "critic_missed")
        self.assertEqual(item["action"], "nudge")
        self.assertTrue(any("comment" in c for c in self.shim.calls))
        self.assertTrue(any("unblock" in c or "promote" in c for c in self.shim.calls))

    def test_closed_task_supervision_is_silent(self):
        root, _rec = self._root(status="done")
        child = self.sa.card("4.1 Готовый отчёт", "team-director", status="done",
                             tenant="room:cafe", parent=root, created_by="team-director")
        self.shim.calls.clear()
        res = self._tick()
        self.assertEqual(int(res.get("skipped") or 0), 1, res)
        self.assertEqual(int(res.get("noticed") or 0), 0)
        self.assertEqual(self.shim.calls, [])
        detail = self._detail(root)
        block = detail.get("supervision") or {}
        self.assertFalse(block.get("active"))
        self.assertEqual(block.get("badge"), "надзор выключен")
        self.assertEqual(block.get("items"), [])

    def test_acceptance_closes_service_block_with_restore_button(self):
        root, _rec = self._root()
        card = self.sa.card("Заглушка initial_status", "team-director", status="blocked",
                            tenant="room:cafe", parent=root, created_by="team-director")
        con = self.sa.connect()
        try:
            con.execute("UPDATE tasks SET block_kind='needs_input', last_failure_error=? WHERE id=?",
                        ("initial_status", card))
            con.commit()
        finally:
            con.close()
        self._tick()
        detail = self._detail(root)
        block = detail.get("supervision") or {}
        self.assertEqual(block.get("closed_count"), 1)
        entry = block["closed"][0]
        self.assertIn("закрыто надзором", entry["label"])
        self.assertEqual([a["id"] for a in entry["actions"]], ["supervision_restore"])
        # Владельцу в «ждёт решения» этой карточки нет.
        self.assertFalse(any(x.get("card_id") == card for x in detail.get("blocked_waiting") or []))
        node = next(n for n in detail["tree"] if n["id"] == card)
        self.assertTrue(node.get("supervision_closed"))
        self.assertFalse(node.get("needs_you"))
        # Кнопка «Вернуть» — штатное действие API.
        status, payload, _headers = self.app.h_request_actions(
            {}, {"action": "supervision_restore", "kind": "card", "id": card}, root)
        self.assertEqual(status, 200)
        self.assertTrue(payload.get("restored"))
        detail2 = self._detail(root)
        node2 = next(n for n in detail2["tree"] if n["id"] == card)
        self.assertFalse(node2.get("supervision_closed"))
        self.assertEqual(detail2["supervision"].get("closed_count"), 0)


class ApprovalExplainTests(unittest.TestCase):
    """B: три строки согласования (что / зачем / что будет), id → названия, пустое скрыто."""

    def setUp(self):
        import tempfile
        self.tmp = Path(tempfile.mkdtemp(prefix="w39gate-"))
        self.cfg = type("_Cfg", (), {"state_dir": self.tmp / "state", "data_dir": self.tmp / "data",
                                     "hermes_home": self.tmp / "hermes", "sandbox": True})()
        self.room = {"id": "cafe", "orchestrator": "team-director", "members": [], "critic": ""}

    def _detail(self, **over):
        base = {"id": "t_w39gate", "title": "Меню кофейни", "next_steps": [], "decisions": [],
                "approvals": [], "open_questions": [], "thread": [], "tree": [],
                "status": "running", "accepted": False, "archived": False}
        base.update(over)
        return base

    def test_each_item_gets_three_explain_lines(self):
        import server.approval_gate as agate
        detail = self._detail(
            next_steps=[{"id": "ns_1", "text": "Заказать витрину у входа в зал", "state": "open",
                         "why": "Витрина нужна для продаж.", "consequence": "Согласиться — создастся карточка закупки; если нет — витрины не будет.",
                         "creates": "карточка закупки"}],
            decisions=[{"id": "d_1", "text": "Ставим кофемашину у входа", "status": "proposed",
                        "why": "Рядом со входом.", "consequence": "Согласиться — поставим у входа; если нет — оставим на складе."}],
            approvals=[{"id": "ap_1", "state": "pending", "actionable": True,
                        "description": "Запуск сборки витрины на сервере", "command": "python build.py",
                        "why": "Нужно проверить сборку.", "consequence": "Согласиться — сборка запустится; если нет — проверим вручную.",
                        "actions": [{"id": "once"}, {"id": "always"}]}])
        agate.apply_gate(self.cfg, self.room, "t_w39gate", detail)
        for kind, key in (("step", "next_steps"), ("decision", "decisions"), ("approval", "approvals")):
            item = detail[key][0]
            self.assertNotIn("gate_unclear", item, (kind, item))
            ex = item["explain"]
            self.assertTrue(ex["what"] and ex["why"] and ex["consequence"], (kind, ex))
            self.assertEqual(ex["missing"], [])
            self.assertEqual(item["what"], ex["what"])
            self.assertEqual(item["why"], ex["why"])
            self.assertEqual(item["consequence"], ex["consequence"])

    def test_item_without_why_or_consequence_is_hidden_and_returned(self):
        import server.approval_gate as agate
        detail = self._detail(next_steps=[{"id": "ns_1", "text": "Как в п. 3", "state": "open"}])
        agate.apply_gate(self.cfg, self.room, "t_w39gate", detail)
        step = detail["next_steps"][0]
        self.assertTrue(step["gate_unclear"])
        self.assertTrue(step["gate_hidden"])
        self.assertFalse(step["needs_you"])
        self.assertIn("не хватает", step["gate_note"])
        self.assertIn("что будет", step["gate_note"])
        returned = detail["approvals_returned"][0]
        self.assertEqual(returned["id"], "ns_1")
        self.assertIn("что будет, если согласиться / если нет", returned["missing"])
        # Совсем без цели задачи — не хватает и «зачем».
        bare = self._detail(title="", next_steps=[{"id": "ns_2", "text": "Позвонить", "state": "open"}])
        agate.apply_gate(self.cfg, self.room, "t_w39gate", bare)
        self.assertIn("зачем", bare["next_steps"][0]["explain"]["missing"])

    def test_raw_ids_are_replaced_with_human_titles(self):
        import server.approval_gate as agate
        detail = self._detail(
            tree=[{"id": "t_abcd1234", "title": "Витрина у входа", "status": "running"}],
            open_questions=[{"id": "q_beef5678", "text": "Какой сорт кофе закупать?"}],
            next_steps=[{"id": "ns_1", "state": "open",
                         "text": "Согласовать t_abcd1234 после ответа q_beef5678",
                         "why": "Нужно для запуска закупки.", "consequence": "Согласиться — закупка стартует; если нет — ждём."}])
        agate.apply_gate(self.cfg, self.room, "t_w39gate", detail)
        step = detail["next_steps"][0]
        visible = " ".join([step["text"], step["why"], step["consequence"],
                             step["explain"]["what"], step["explain"]["why"]])
        self.assertNotIn("t_abcd1234", visible)
        self.assertNotIn("q_beef5678", visible)
        self.assertIn("Витрина у входа", visible)
        self.assertIn("Какой сорт кофе закупать?", visible)
        self.assertEqual(step["id"], "ns_1")          # id остаётся (title-атрибут UI)
        self.assertIn("t_abcd1234", step["explain"]["ids"])

    def test_step_consequence_from_creates_and_starts(self):
        import server.approval_gate as agate
        detail = self._detail(next_steps=[{
            "id": "ns_1", "text": "Запустить сборку витрины", "state": "open",
            "why": "Нужно проверить витрину.", "creates": "карточка «Сборка витрины»",
            "starts": "проверка критика"}])
        agate.apply_gate(self.cfg, self.room, "t_w39gate", detail)
        ex = detail["next_steps"][0]["explain"]
        self.assertIn("создастся", ex["consequence"])
        self.assertIn("Сборка витрины", ex["consequence"])
        self.assertIn("запустится", ex["consequence"])
        self.assertIn("проверка критика", ex["consequence"])

    def test_duty_templates_require_three_fields_and_supervision(self):
        import server.duty_templates as duty
        self.assertIn("what", duty.APPROVAL_FORMAT_HINT)
        self.assertIn("consequence", duty.APPROVAL_FORMAT_HINT)
        self.assertIn("approval_format", duty.list_templates())
        ids = [t["id"] for t in duty.list_templates()["templates"]]
        self.assertIn("supervision", ids)
        sup_tpl = next(t for t in duty.list_templates()["templates"] if t["id"] == "supervision")
        self.assertIn("ПРИЧИНУ", sup_tpl["wizard"]["prompt"])
        self.assertIn("надзиратель", sup_tpl["wizard"]["prompt"].lower())

    def test_overflow_checker_guards_null_and_empty_gaps(self):
        source = (ROOT / "tools" / "check_overflow.py").read_text(encoding="utf-8")
        self.assertIn("literal-null", source)
        self.assertIn("empty-gap", source)
        self.assertIn("GAP_HOSTS", source)
        css = (ROOT / "web" / "css" / "w38.css").read_text(encoding="utf-8")
        self.assertIn(".w38-sub--wait > .w38-sub__title", css)
        self.assertIn("flex: 0 0 auto", css)
        self.assertIn(".w38-q__discretion", css)
        self.assertIn(".w38-q__suggest", css)


if __name__ == "__main__":
    unittest.main()
