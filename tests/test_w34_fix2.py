# -*- coding: utf-8 -*-
"""F3 волны 34: доводка C1/C2/E после критика.

Проверяется поведение, а не наличие полей:

* «не учтено» не показывается, пока по задаче идёт работа (activity=working):
  своя карточка завершена, но другая ещё открыта — сообщение «в работе»;
* заголовок НОВОЙ карточки-сообщения берёт имя владельца из настройки
  (по умолчанию «Уточнение от человека»), старый заголовок остаётся для поиска;
* подпись автора `mikhail` в ответах API — имя владельца, не «Михаил»;
* видимые строки серверного вывода (подписи, заголовки, тело карточки) не
  называют владельца по имени; служебные метки в тексте комментариев —
  это ДАННЫЕ, их не трогаем (клиент заменяет маркер при отображении).

    python -m unittest tests.test_w34_fix2 -v

Данные вымышленные (кофейня, химчистка, грузоперевозки), модели не вызываются.
"""
from __future__ import annotations

import ast
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
for path in (str(ROOT), str(ROOT / "tools")):
    if path not in sys.path:
        sys.path.insert(0, path)

import server.delivery as delivery_mod  # noqa: E402
import server.thread as thread_mod     # noqa: E402


def _cfg(tmp: str):
    return SimpleNamespace(state_dir=Path(tmp), data_dir=Path(tmp))


class DeliveryWhileWorkingTest(unittest.TestCase):
    """C-14: «не учтено» — вывод по всей задаче, а не по одной карточке."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="w34fix2-state-")
        self.cfg = _cfg(self.tmp)
        self.item = {"id": "c1", "at": 1000, "author_kind": "mikhail", "text": "уточнение"}

    def _state(self, cards, **kwargs):
        base = dict(human_items=[self.item], cards=cards, versions=[],
                    journal={"c1": {"card_id": "t_done0001"}})
        base.update(kwargs)
        return delivery_mod.delivery_for(self.cfg, "t_root0001", self.item, **base)

    def test_card_done_but_task_working_is_not_not_accounted(self):
        cards = [
            {"id": "t_done0001", "status": "done", "finished_at": 1200},
            {"id": "t_run0002", "status": "running", "started_at": 1100},
        ]
        out = self._state(cards)
        self.assertEqual(out["state"], "working",
                         "пока в дереве есть работа, «не учтено» — преждевременно")
        self.assertNotIn("не учтено", out["reason"])
        self.assertEqual(delivery_mod.activity_of({"tree": cards})["state"], "working")

    def test_card_done_and_task_done_is_not_accounted(self):
        cards = [{"id": "t_done0001", "status": "done", "finished_at": 1200}]
        out = self._state(cards)
        self.assertEqual(out["state"], "not_accounted",
                         "работа кончилась, версии нет — это по-прежнему «не учтено»")

    def test_other_open_statuses_count_as_work(self):
        for status in ("queued", "ready", "triage", "blocked", "paused"):
            cards = [{"id": "t_done0001", "status": "done", "finished_at": 1200},
                     {"id": "t_other02", "status": status}]
            out = self._state(cards)
            self.assertEqual(out["state"], "working", status)


class NoteTitleTest(unittest.TestCase):
    """C-15: заголовок карточки — из настройки, старый заголовок — только поиск."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="w34fix2-title-")
        self.cfg = _cfg(self.tmp)

    def tearDown(self):
        path = Path(self.tmp) / "owner.json"
        if path.exists():
            os.remove(path)

    def test_default_title_has_no_name(self):
        title = thread_mod.note_title(self.cfg)
        self.assertEqual(title, "Уточнение от человека")
        self.assertNotIn("Михаил", title)
        self.assertTrue(title.startswith(thread_mod.NOTE_TITLE_PREFIX))

    def test_title_takes_owner_name(self):
        delivery_mod.set_owner(self.cfg, "Анна")
        title = thread_mod.note_title(self.cfg)
        self.assertIn("Анна", title)
        self.assertNotIn("Михаил", title)
        self.assertTrue(title.startswith(thread_mod.NOTE_TITLE_PREFIX))

    def test_legacy_title_is_still_found(self):
        """Карточки, созданные до волны 34, не теряются при пакетировании."""
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.execute("CREATE TABLE tasks (id TEXT, title TEXT, body TEXT, status TEXT, "
                    "assignee TEXT, created_at INT, idempotency_key TEXT, tenant TEXT)")
        root = "t_root0001"
        con.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?)",
                    ("t_old00001", thread_mod.NOTE_TITLE, "Запрос: %s «Кофейня»" % root,
                     "done", "team-lead", 1, "", "room:cafe"))
        con.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?)",
                    ("t_new00001", thread_mod.note_title(self.cfg), "Запрос: %s «Кофейня»" % root,
                     "todo", "team-lead", 2, "", "room:cafe"))
        con.commit()
        try:
            cards = thread_mod._note_cards(
                con, root, "room:cafe",
                (thread_mod.note_title(self.cfg), thread_mod.NOTE_TITLE))
        finally:
            con.close()
        ids = {str(card["id"]) for card in cards}
        self.assertEqual(ids, {"t_old00001", "t_new00001"},
                         "поиск понимает и новый, и прежний заголовок")


class OwnerLabelTest(unittest.TestCase):
    """C-15: подписи API не называют владельца по имени."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="w34fix2-label-")
        self.cfg = _cfg(self.tmp)
        self.room = {"id": "cafe", "title": "Кофейня", "orchestrator": "team-lead",
                     "members": [], "tenant": "room:cafe"}

    def test_author_label_for_owner(self):
        self.assertEqual(thread_mod.author_label(self.cfg, self.room, "mikhail"), "Вы")
        self.assertNotIn("Михаил", thread_mod.author_label(self.cfg, self.room, "mikhail"))

    def test_comment_item_label(self):
        row = {"id": 7, "author": "mikhail", "body": "[Михаил · решение d_1] Принять",
               "created_at": 1000, "task_id": "t_root0001"}
        item = thread_mod._comment_item(self.cfg, self.room, row, {})
        self.assertEqual(item["author_label"], "Вы")
        # Метка в тексте — данные для разбора; клиент заменяет её при отображении.
        self.assertIn("[Михаил · решение", item["text"])

    def test_note_body_does_not_call_owner_by_name(self):
        row = {"title": "Кофейня", "status": "running"}
        body = thread_mod.build_note_body(self.cfg, self.room, "t_root0001", row, "Текст")
        self.assertNotIn("Михаил", body, "тело карточки читает руководитель — имя не нужно")
        self.assertIn("СООБЩЕНИЕ ВЛАДЕЛЬЦА", body)


class VisibleServerTextScanTest(unittest.TestCase):
    """Сканер видимых текстов сервера: подписи/заголовки не называют владельца.

    Служебные метки (`NOTE_MARK`, `ACK_MARK`, старый `NOTE_TITLE`) — исключения:
    это данные для поиска/разбора, а не видимая подпись.
    """

    ALLOWED = {"NOTE_MARK", "ACK_MARK", "NOTE_TITLE", "NOTE_TITLE_PREFIX"}
    VISIBLE_KEYS = {"author_label", "title", "label", "message", "reason", "text"}

    def test_no_mikhail_in_visible_dict_values(self):
        src = (ROOT / "server" / "thread.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        bad = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) \
                    and isinstance(node.value.value, str) and "Михаил" in node.value.value:
                names = [target.id for target in node.targets if isinstance(target, ast.Name)]
                if not set(names) & self.ALLOWED:
                    bad.append((node.lineno, node.value.value[:60]))
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if not (isinstance(key, ast.Constant) and key.value in self.VISIBLE_KEYS):
                        continue
                    if isinstance(value, ast.Constant) and isinstance(value.value, str) \
                            and "Михаил" in value.value:
                        bad.append((getattr(key, "lineno", 0), value.value[:60]))
        self.assertEqual(bad, [], "видимые строки сервера — без имени владельца: %r" % bad)

    def test_routes_notes_actor_defaults_use_setting(self):
        """Подпись автора записи «Особенности» — из настройки, а не «Михаил»."""
        src = (ROOT / "server" / "routes_notes.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        docstrings = set()
        for node in ast.walk(tree):
            body = getattr(node, "body", None)
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                    and body and isinstance(body[0], ast.Expr) \
                    and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                docstrings.add(id(body[0].value))
        bad = [node.lineno for node in ast.walk(tree)
               if isinstance(node, ast.Constant) and isinstance(node.value, str)
               and "Михаил" in node.value and id(node) not in docstrings]
        self.assertEqual(bad, [], "строки routes_notes.py с именем владельца: %r" % bad)

    def test_server_modules_do_not_name_owner(self):
        for name in ("export.py", "ics.py", "delivery.py", "routes_delivery.py"):
            src = (ROOT / "server" / name).read_text(encoding="utf-8")
            self.assertNotIn("Михаил", src, "%s: подпись — из настройки владельца" % name)


if __name__ == "__main__":
    unittest.main()
