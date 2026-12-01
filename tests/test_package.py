# -*- coding: utf-8 -*-
"""W32-B2: пакет задачи — вопросы одной темой, рамки, подзадачи, «пакет» (Д37/38/43/40).

Что проверяется:

* **Д37** — один вопрос одна тема: тот же ``q_id`` не даёт второй карточки, а вопрос
  по уже ОТВЕЧЕННОЙ теме закрывается прежним ответом (``closed_by_answer``), а не
  переспрашивается; снятый без ответа близнец живого вопроса не прячет.
* **Д38** — рамки задачи: правило в контракте руководителя и критика, проверка нашим
  слоем (``context_pack.scope_check``) помечает постороннюю тему как «предложение с
  обоснованием», а не как сделанную работу.
* **Д43** — подзадачи создаются только по «да» через существующее предложение задач;
  пакет не создаёт ничего сам и знает, какая ветка уже стала задачей.
* **Д40** — «Утверждённый пакет» (только согласованное) и «Журнал обсуждения» (вся
  история): отвергнутое и спорное в пакет НЕ попадает; ``package_handover {room_id}``
  создаёт задачу в другой комнате со ссылкой на пакет и работу НЕ запускает
  (карточка в ``triage`` без исполнителя), повтор второй задачи не создаёт.

Данные вымышленные (кофейня, химчистка). Файлы пакета — только во временном каталоге
песочницы (`tests.helpers.Sandbox`), CLI Hermes подменён shim'ом; реальная доска,
живой 8777 и ``%LOCALAPPDATA%\\hermes`` не трогаются.

    python -m unittest tests.test_package -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.context_pack as cp            # noqa: E402
import server.contract as contract_mod      # noqa: E402
import server.package_export as pkg         # noqa: E402
import server.questions as q_mod            # noqa: E402
from server.app_common import ACTION_ALLOWED, ACTION_REQUIRED   # noqa: E402
from tests.test_answers import _Base        # noqa: E402

ROOM = "cafe"
TARGET = "fn"
FRAME = "Посчитать цену набора из 6 суфле и сравнить с прошлым расчётом"


class FakeCfg:
    """Мини-конфиг: пакету нужен только ``data_dir`` (временный каталог)."""

    def __init__(self, base: Path):
        self.data_dir = base / "data"
        self.vault_dir = base / "vault"
        self.state_dir = self.data_dir / "state"


def _detail(items=None, branches=None, questions=None, decisions=None, step="approved"):
    """Деталь задачи в форме контракта (план — как его отдаёт B1)."""
    plan = {"state": step, "version": 1, "items": list(items or []),
            "branches": list(branches or []), "agreed": 0, "total": len(items or []),
            "approved_at": 0, "handed_over": None}
    return {"id": "t_1a2b3c4d", "title": "Цена набора из 6 суфле",
            "text": FRAME, "plan": plan, "open_questions": list(questions or []),
            "decisions": list(decisions or []), "next_steps": [], "thread": []}


def _item(item_id, text, status, kind="step"):
    return {"id": item_id, "text": text, "kind": kind, "status": status,
            "needs_material": False, "thread": [], "updated_at": 0}


# ------------------------------------------------------------------ Д37 ---
class OneQuestionOneTopicTests(unittest.TestCase):
    """Д37: один вопрос — одна тема, ответ не переспрашивается."""

    def test_same_q_id_is_one_question(self):
        questions = [{"id": "q_1", "text": "Доставка на старте: самовывоз или курьер по городу?"},
                     {"id": "q_1", "text": "Доставляем сами или наёмным курьером в первую неделю?"},
                     {"id": "q_2", "text": "Смена курьера: один человек на весь день или два?"}]
        visible, hidden = q_mod.dedupe([dict(item) for item in questions])
        self.assertEqual([item["id"] for item in visible], ["q_1", "q_2"])
        self.assertEqual(len(hidden), 1)
        self.assertEqual(hidden[0]["duplicate_of"], "q_1")

    def test_answered_topic_is_not_asked_again(self):
        answered = {"id": "q_a", "text": "Кто ведёт реестр клиентов — администратор или я сам?",
                    "answered": True, "answer_state": "applied",
                    "answer": "Реестр ведёт администратор, доступ только у него.", "answered_at": 100}
        again = {"id": "q_b", "text": "Кто ведёт реестр клиентов — администратор или я сам?"}
        visible, hidden = q_mod.dedupe([dict(answered), dict(again)])
        self.assertEqual([item["id"] for item in visible], ["q_a"])
        self.assertEqual(len(hidden), 1)
        closed = hidden[0]
        self.assertTrue(closed["answered"])
        self.assertEqual(closed["duplicate_of"], "q_a")
        self.assertEqual(closed["auto_closed"], "topic_answered")
        self.assertIn("администратор", closed["closed_by_answer"]["text"])
        summary = q_mod.summary(visible, hidden)
        self.assertEqual(summary["open"], 0, "отвеченная тема не «ждёт вас»")
        self.assertEqual(summary["closed_by_answer"], 1)

    def test_dismissed_twin_does_not_hide_live_question(self):
        """Снятый без ответа близнец — не ответ: живой вопрос остаётся видимым."""
        dismissed = {"id": "q_x", "text": "Сколько стоит химчистка пуховика?",
                     "dismissed": True, "answered": False, "answer_state": "dismissed"}
        live = {"id": "q_y", "text": "Сколько стоит химчистка пуховика?"}
        visible, hidden = q_mod.dedupe([dict(dismissed), dict(live)])
        self.assertIn("q_y", [item["id"] for item in visible])
        self.assertEqual(hidden, [])


# ------------------------------------------------------------------ Д38 ---
class ScopeTests(unittest.TestCase):
    """Д38: рамки задачи в контракте и проверка нашим слоем."""

    def test_contract_carries_scope_rule_for_lead_and_critic(self):
        rule = contract_mod.scope_rule()
        self.assertIn("Рамки задачи", rule)
        self.assertIn("ветки и подзадачи", rule)
        critic = contract_mod.build_critic_body({"id": ROOM, "title": "Кофейня"},
                                                FRAME, "Ответ руководителя", None)
        self.assertIn("Рамки задачи", critic, "критик должен видеть рамки задачи")

    def test_out_of_scope_item_is_a_proposal_not_work(self):
        found = cp.scope_check(FRAME, [
            _item("p1", "Сравнить цену суфле с прошлым расчётом", "agreed"),
            _item("p2", "Открыть второй пункт приёма химчистки в другом районе", "agreed"),
        ])
        self.assertEqual(found["checked"], 2)
        self.assertEqual(found["count"], 1)
        row = found["out_of_scope"][0]
        self.assertEqual(row["id"], "p2")
        self.assertTrue(row["needs_proposal"])
        self.assertIn("посторонняя", row["reason"])

    def test_short_items_are_skipped_not_blamed(self):
        found = cp.scope_check(FRAME, [{"id": "p1", "text": "Сроки"}])
        self.assertEqual(found["count"], 0)
        self.assertEqual(found["skipped"], 1)

    def test_package_reports_scope_issues(self):
        detail = _detail(items=[_item("p1", "Открыть второй пункт приёма химчистки", "agreed")])
        cfg = FakeCfg(Path(tempfile.mkdtemp(prefix="w32-b2-scope-")))
        got = pkg.view(cfg, {"id": ROOM, "title": "Кофейня"}, "t_1a2b3c4d", detail)
        self.assertEqual(got["scope"]["count"], 1)
        self.assertTrue(got["scope"]["out_of_scope"][0]["needs_proposal"])


# ------------------------------------------------------------- Д40 файлы ---
class PackageFilesTests(unittest.TestCase):
    """Д40: «Утверждённый пакет» — только согласованное, журнал — вся история."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="w32-b2-pkg-"))
        self.cfg = FakeCfg(self.base)
        self.room = {"id": ROOM, "title": "Кофейня"}
        self.detail = _detail(
            items=[_item("p1", "Сравнить цену набора с прошлым расчётом", "agreed"),
                   _item("p2", "Заменить поставщика упаковки на второго", "disputed"),
                   _item("p3", "Сделать скидку 20 процентов на всё меню", "rejected"),
                   _item("p4", "Проверить сроки поставки", "proposed")],
            questions=[{"id": "q_1", "text": "Кто везёт заказы?", "answered": True,
                        "answer_state": "applied", "answer": "Курьер по городу.", "answered_at": 5},
                       {"id": "q_2", "text": "Сколько стоит упаковка?", "answered": False}],
            decisions=[{"id": "d_1", "text": "Берём поставщика упаковки №2", "status": "accepted"},
                       {"id": "d_2", "text": "Покупаем вторую печь", "status": "rejected"}],
            step="approved")

    def test_rejected_and_disputed_are_not_in_the_package(self):
        built = pkg.build(self.cfg, self.room, "t_1a2b3c4d", self.detail)
        approved = (Path(self.cfg.data_dir) / built["files"]["approved"]).read_text(encoding="utf-8")
        journal = (Path(self.cfg.data_dir) / built["files"]["journal"]).read_text(encoding="utf-8")
        self.assertIn("Сравнить цену набора", approved)
        self.assertIn("Курьер по городу", approved)
        self.assertIn("Берём поставщика упаковки №2", approved)
        self.assertNotIn("Заменить поставщика упаковки", approved, "спорное не в пакете")
        self.assertNotIn("скидку 20 процентов", approved, "отвергнутое не в пакете")
        self.assertNotIn("вторую печь", approved, "отвергнутое решение не в пакете")
        # вся история — в журнале
        for text in ("Заменить поставщика упаковки", "скидку 20 процентов", "вторую печь",
                     "Сколько стоит упаковка"):
            self.assertIn(text, journal)
        self.assertEqual(built["state"], "approved")
        self.assertEqual(built["counts"]["items_agreed"], 1)
        self.assertEqual(built["counts"]["items_disputed"], 1)
        self.assertEqual(built["counts"]["items_rejected"], 1)

    def test_build_is_idempotent_and_lives_in_data_dir(self):
        first = pkg.build(self.cfg, self.room, "t_1a2b3c4d", self.detail)
        second = pkg.build(self.cfg, self.room, "t_1a2b3c4d", self.detail)
        self.assertEqual(first["files"], second["files"])
        # P2: наружу отдаём относительный путь, не раскладку машины
        for value in first["files"].values():
            self.assertFalse(Path(value).is_absolute(), value)
            self.assertTrue(value.startswith("packages/"), value)
        self.assertTrue((Path(self.cfg.data_dir) / first["files"]["approved"]).is_file())
        self.assertEqual(len(list(self.base.rglob("approved-package.md"))), 1)


    def test_unapproved_plan_builds_a_draft(self):
        detail = _detail(items=[_item("p1", "Сравнить цену набора", "proposed")], step="discussing")
        built = pkg.build(self.cfg, self.room, "t_1a2b3c4d", detail)
        self.assertEqual(built["state"], "draft")
        self.assertFalse(built["approved"])
        self.assertTrue(any("не согласован" in line for line in built["warnings"]))

    # P2: без плана пакет не утверждён, даже если есть ответы и принятые решения
    def test_no_plan_means_not_approved(self):
        detail = _detail(items=[], step="none",
                         questions=[{"id": "q_1", "text": "Кто везёт заказы?", "answered": True,
                                     "answer_state": "applied", "answer": "Курьер.", "answered_at": 5}],
                         decisions=[{"id": "d_1", "text": "Берём поставщика №2", "status": "accepted"}])
        self.assertFalse(pkg.is_approved(detail))
        built = pkg.build(self.cfg, self.room, "t_1a2b3c4d", detail)
        self.assertEqual(built["state"], "draft")
        with self.assertRaises(PermissionError):
            pkg.handover(self.cfg, self.room, "t_1a2b3c4d",
                         {"id": "fn", "title": "Химчистка"}, detail)

    # P2: решения-эхо и superseded не попадают в «Утверждённый пакет»
    def test_superseded_and_echo_decisions_excluded(self):
        detail = _detail(
            items=[_item("p1", "Сравнить цену набора", "agreed")], step="approved",
            decisions=[{"id": "d_1", "text": "Берём поставщика упаковки №2", "status": "accepted"},
                       {"id": "d_2", "text": "Берём поставщика упаковки №2 — принято",
                        "status": "superseded", "open": False},
                       {"id": "d_3", "text": "Берём поставщика упаковки №2 (эхо)", "status": "proposed",
                        "echo": True, "open": False}])
        got = [row["text"] for row in pkg.accepted_decisions(detail)]
        self.assertEqual(got, ["Берём поставщика упаковки №2"])



# --------------------------------------------------- Д43/Д40 через сервер ---
class PackageApiTests(_Base):
    """Действия пакета настоящими маршрутами приложения (песочница + shim CLI)."""

    def _qid(self, rid: str) -> str:
        return str(self.question_of(rid)["id"])

    def _answer(self, rid: str) -> None:
        status, payload, _ = self.answer(rid, self._qid(rid), "Курьер по городу, 1 человек.")
        self.assertEqual(status, 200, payload)

    def _approve_plan(self, rid: str) -> None:
        """Согласованный план в файле плана (B1) — без него пакет не утверждён (P2)."""
        import time as _time

        import server.task_plan as plan_mod
        at = int(_time.time())
        plan_mod.save(self.cfg, ROOM, {
            "rid": rid, "version": 2, "approved_at": at,
            "items": [{"id": "p1", "text": "Проверить сроки поставки упаковки",
                       "kind": "step", "status": "agreed", "needs_material": False,
                       "thread": [{"at": at, "by": "человек", "kind": "agree",
                                   "text": "Согласен", "attachments": []}],
                       "updated_at": at}]})

    def test_get_package_reports_state_none(self):
        rid = self.rid()
        status, payload, _ = self.app.dispatch("GET", "/api/requests/%s/package" % rid, {}, {})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["package"]["state"], "none")
        self.assertFalse(payload["approved"])
        self.assertIn("scope", payload["package"])

    def test_build_writes_two_files(self):
        rid = self.rid()
        self._answer(rid)
        status, payload, _ = self.actions(rid, action="package_build")
        self.assertEqual(status, 200, payload)
        package = payload["package"]
        # P2: один ответ — ещё не согласованный план, пакет только черновик
        self.assertEqual(package["state"], "draft", package)
        self.assertFalse(package["approved"])
        self._approve_plan(rid)
        status, payload, _ = self.actions(rid, action="package_build")
        self.assertEqual(status, 200, payload)
        package = payload["package"]
        self.assertEqual(package["state"], "approved", package)
        base = Path(self.cfg.data_dir)
        approved_rel = package["files"]["approved"]
        journal_rel = package["files"]["journal"]
        self.assertFalse(Path(approved_rel).is_absolute(), "абсолютный путь наружу не отдаём")
        approved = base / approved_rel
        journal = base / journal_rel
        self.assertTrue(approved.is_file())
        self.assertTrue(journal.is_file())
        self.assertIn("Утверждённый пакет", approved.read_text(encoding="utf-8"))
        self.assertIn("Журнал обсуждения", journal.read_text(encoding="utf-8"))
        # после перезагрузки страницы пакет читается тем же маршрутом
        status, again, _ = self.app.dispatch("GET", "/api/requests/%s/package" % rid, {}, {})
        self.assertEqual(status, 200)
        self.assertEqual(again["package"]["state"], "approved")
        self.assertEqual(again["package"]["files"]["approved"], approved_rel)

    def test_package_get_sees_approved_plan_without_page(self):
        """P0-регрессия: пакет видит план и БЕЗ детали страницы задачи.

        QA: передача давала 409, потому что `_package_detail` не добавлял `plan`
        (`task_plan.attach`), и `is_approved` видел пустой план. Здесь маршрут
        пакета сам собирает план: счётчики «согласовано» непустые, передача
        проходит, карточка встаёт в blocked и повтор её не дублирует.
        """
        rid = self.rid()
        self._approve_plan(rid)
        status, payload, _ = self.app.dispatch(
            "GET", "/api/requests/%s/package" % rid, {}, {})
        self.assertEqual(status, 200, payload)
        package = payload["package"]
        self.assertEqual(package["counts"]["items_agreed"], 1,
                         "план не виден пакету — счётчик согласованного пуст")
        self.assertEqual([row["text"] for row in package["sections"]["items"]],
                         ["Проверить сроки поставки упаковки"])
        self.shim.calls.clear()
        status, payload, _ = self.actions(rid, action="package_handover", room_id=TARGET)
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["task_id"])
        self.assertFalse(payload["duplicate"])
        creates = [argv for argv in self.shim.calls if "create" in argv]
        self.assertEqual(len(creates), 1)
        argv = creates[0]
        self.assertEqual(argv[argv.index("--initial-status") + 1], "blocked")
        self.assertNotIn("--assignee", argv)
        status, again, _ = self.actions(rid, action="package_handover", room_id=TARGET)
        self.assertEqual(status, 200, again)
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["task_id"], payload["task_id"])
        self.assertEqual(len([a for a in self.shim.calls if "create" in a]), 1,
                         "повторная передача не создала вторую карточку")

    def test_handover_creates_task_without_starting_work(self):
        rid = self.rid()
        self._answer(rid)
        self._approve_plan(rid)
        self.shim.calls.clear()
        self.shim.bodies.clear()
        status, payload, _ = self.actions(rid, action="package_handover", room_id=TARGET)
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["task_id"])
        self.assertFalse(payload["duplicate"])
        creates = [argv for argv in self.shim.calls if "create" in argv]
        self.assertEqual(len(creates), 1, "одна карточка на передачу")
        argv = creates[0]
        # P0-1: карточка передачи рождается сразу в blocked (в triage её разобрал бы декомпозер)
        self.assertIn("--initial-status", argv)
        self.assertEqual(argv[argv.index("--initial-status") + 1], "blocked")
        self.assertNotIn("--triage", argv)
        self.assertNotIn("--assignee", argv)
        body = self.shim.bodies[-1]
        self.assertIn("ПЕРЕДАЧА", body)
        self.assertIn("не начата", body)
        self.assertIn(payload["files"]["approved"], body)
        # повтор в ту же комнату — второй карточки нет
        status, again, _ = self.actions(rid, action="package_handover", room_id=TARGET)
        self.assertEqual(status, 200, again)
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["task_id"], payload["task_id"])
        self.assertEqual(len([a for a in self.shim.calls if "create" in a]), 1)

    def test_handover_refuses_same_room_and_unknown_room(self):
        rid = self.rid()
        self._answer(rid)
        status, payload, _ = self.actions(rid, action="package_handover", room_id=ROOM)
        self.assertEqual(status, 409, payload)
        self.assertEqual(payload["error"]["code"], "same_room")
        status, payload, _ = self.actions(rid, action="package_handover", room_id="no-such-room")
        self.assertEqual(status, 404, payload)

    def test_handover_requires_approved_package(self):
        rid = self.rid()
        status, payload, _ = self.actions(rid, action="package_handover", room_id=TARGET)
        self.assertEqual(status, 409, payload)
        self.assertEqual(payload["error"]["code"], "package_not_approved")

    def test_actions_are_declared(self):
        for name in ("package_build", "package_handover"):
            self.assertIn(name, ACTION_ALLOWED)
        self.assertEqual(ACTION_REQUIRED.get("package_handover"), ("room_id",))


if __name__ == "__main__":
    unittest.main()
