# -*- coding: utf-8 -*-
"""Свод-картина (волна 33, пакет S2; дефекты 65, 69-данные, 71, 75; контракт K2).

Проверяем на ПЕСОЧНИЦЕ (своя доска, поддельный дом Hermes):

* блок `picture` в мета-данных руководителя (JSON в тексте комментария) → поле
  `picture` в деталях задачи и `GET …/picture`; нет блока — `present: false`
  (старая задача показывает прежний свод, а не ошибку);
* валидация и усечение по лимитам (24 блока, 12 решений, 5 главных файлов,
  240/1500/300/200 знаков) с пометкой `truncated`;
* подписи по виду результата (code / strategy / research / document / outreach /
  other) — универсальность, не только платформа;
* связи только между существующими блоками; ссылка на блок без такого блока
  отбрасывается, а не висит битой;
* версия картины — по числу РАЗНЫХ картин, повтор того же блока версию не двигает;
* чистота главных файлов: `clean`/`issues` только для файлов из разрешённых
  каталогов, папка и файл вне каталогов — «не проверено»;
* `GET …/files-check`; действие `picture_request` — через механизм K3
  (`svod_feedback.send_to_lead`, в тесте фейк) и запасным путём — сообщением от
  человека; повтор в окне 60 с второго сообщения не шлёт;
* живой HTTP песочницы (порт 8910).

    python -m unittest tests.test_w33_picture -v

Данные вымышленные (кофейня, химчистка, грузоперевозки). Модели не вызываются.
"""
from __future__ import annotations

import contextlib
import json
import socket
import sys
import threading
import time
import types
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.app as app_mod                     # noqa: E402
import server.picture as picture_mod             # noqa: E402
import server.purity as purity_mod               # noqa: E402
import server.registry as registry_mod           # noqa: E402
import server.contract_w33_picture as contract_mod  # noqa: E402
from tests.helpers import Sandbox, SimAgents     # noqa: E402

ROOM = {"id": "cafe", "title": "Кофейня у парка", "board": "team",
        "tenant": "room:cafe", "orchestrator": "team-director",
        "critic": "team-critic", "critic_pass": True,
        "members": [{"profile": "team-director", "role": "orchestrator"},
                    {"profile": "team-ops", "role": "worker"},
                    {"profile": "team-critic", "role": "critic"}]}

CLEAN_TEXT = """# ТЗ для кодера — витрина кофейни

## Цель
Страница витрины с четырьмя напитками и ценой на месяц.
"""
DIRTY_TEXT = """# Свод по химчистке

Агент предложил два варианта, потом отвергли доставку. TODO: прайс.
"""


def picture_block(**kw) -> dict:
    base = {
        "result_kind": "code",
        "version": 1,
        "headline": "Витрина кофейни собрана и проверена на телефоне",
        "summary_md": "Страница витрины: четыре напитка, цена на месяц, закупка зерна.",
        "blocks": [
            {"id": "b1", "title": "Витрина", "status": "done",
             "function": "Показывает меню и цену на месяц",
             "links": [{"kind": "file", "path": "C:/Team/cafe/vitrina.md",
                        "title": "Открыть макет"},
                       {"kind": "block", "ref": "b2"}]},
            {"id": "b2", "title": "Прайс", "status": "partial",
             "function": "Считает закупку зерна на месяц"},
            {"id": "b3", "status": "done"},          # без названия — пропуск
        ],
        "edges": [{"from": "b1", "to": "b2", "label": "берёт цены"},
                  {"from": "b1", "to": "nope"},   # такого блока нет
                  {"from": "b2", "to": "b2"}],    # петля
        "decisions": [{"id": "d1", "text": "Четыре напитка в меню"},
                      {"text": "Цена 55 на месяц"}],
        "key_files": [{"title": "Открыть ТЗ для кодера",
                       "path": "C:/Team/cafe/tz.md", "kind": "file"}],
    }
    base.update(kw)
    return base


def payload(block: dict) -> dict:
    return {"task_kind": "single", "summary": "Картина результата.", "picture": block}


def comment_text(block: dict) -> str:
    return ("[Руководитель · свод]\nКартина результата.\n```json\n%s\n```"
            % json.dumps(payload(block), ensure_ascii=False))


class PictureDomainTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._stack = contextlib.ExitStack()
        cls.sb = cls._stack.enter_context(Sandbox())
        cls.cfg = cls.sb.cfg
        cls.sim = SimAgents(cls.sb)
        cls.real_before = cls.sb.snapshot_real()
        cls.files = Path(cls.cfg.allowed_roots[0])
        cls.files.mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.sb.assert_real_untouched(cls.real_before)
        finally:
            cls._stack.close()

    # --- помощники -------------------------------------------------------
    def _root(self, title: str = "Собрать витрину кофейни") -> str:
        root_id = self.sim.card(title, "team-director", status="todo", tenant="room:cafe",
                                body="Собрать витрину кофейни")
        registry_mod.add_request(self.cfg, "cafe", {
            "root_id": root_id, "slug": "r-pic-%s" % root_id[2:], "title": title,
            "text": "Собрать витрину кофейни", "created_at": 1,
            "critic": False, "mode": "auto", "extra_cards": [],
        })
        return root_id

    def _post(self, root_id: str, block: dict) -> None:
        self.sim.comment(root_id, "team-director", comment_text(block))

    def _file(self, name: str, text: str) -> Path:
        path = self.files / name
        path.write_text(text, encoding="utf-8")
        return path

    # --- нет блока: старая задача ---------------------------------------
    def test_01_old_svod_without_picture(self):
        root_id = self._root("Задача без картины")
        picture = picture_mod.view(self.cfg, ROOM, root_id)
        self.assertFalse(picture["present"])
        self.assertEqual(picture["blocks"], [])
        self.assertEqual(picture["labels"], {"block": "часть", "blocks": "части"})
        self.assertEqual(picture["source"], "derived")
        self.assertEqual(picture["limits"], picture_mod.LIMITS)
        detail: dict = {"id": root_id, "thread": []}
        picture_mod.attach(self.cfg, ROOM, {}, detail)
        self.assertIn("picture", detail)
        self.assertFalse(detail["picture"]["present"])

    # --- полная картина ---------------------------------------------------
    def test_02_full_picture(self):
        root_id = self._root()
        self._post(root_id, picture_block())
        picture = picture_mod.view(self.cfg, ROOM, root_id)
        self.assertTrue(picture["present"])
        self.assertEqual(picture["result_kind"], "code")
        self.assertEqual(picture["labels"], {"block": "блок", "blocks": "блоки"})
        self.assertEqual([b["id"] for b in picture["blocks"]], ["b1", "b2"])
        self.assertEqual(picture["blocks"][0]["status"], "done")
        self.assertEqual(picture["blocks"][1]["status"], "partial")
        self.assertEqual(picture["edges"], [{"from": "b1", "to": "b2", "label": "берёт цены"}])
        links = picture["blocks"][0]["links"]
        self.assertEqual(links[0]["kind"], "file")
        self.assertEqual(links[0]["title"], "Открыть макет")
        self.assertEqual(links[1], {"kind": "block", "title": "Прайс", "ref": "b2"})
        self.assertEqual([d["text"] for d in picture["decisions"]],
                         ["Четыре напитка в меню", "Цена 55 на месяц"])
        self.assertEqual(picture["key_files"][0]["title"], "Открыть ТЗ для кодера")
        self.assertFalse(picture["truncated"])

    def test_03_link_to_missing_block_is_dropped(self):
        root_id = self._root("Ссылка на несуществующий блок")
        block = picture_block(blocks=[{"id": "b1", "title": "Витрина",
                                       "links": [{"kind": "block", "ref": "zzz"}]}])
        self._post(root_id, block)
        picture = picture_mod.view(self.cfg, ROOM, root_id)
        self.assertEqual(picture["blocks"][0]["links"], [])

    def test_03b_duplicate_block_ids_become_unique(self):
        picture = picture_mod.normalize({"blocks": [{"id": "b1", "title": "Витрина"},
                                                    {"id": "b1", "title": "Прайс"}],
                                         "edges": [{"from": "b1", "to": "b1_2"}]})
        self.assertEqual([b["id"] for b in picture["blocks"]], ["b1", "b1_2"])
        self.assertEqual(picture["edges"], [{"from": "b1", "to": "b1_2"}])

    # --- виды результата ---------------------------------------------------
    def test_04_labels_for_every_kind(self):
        expected = {"code": ("блок", "блоки"), "strategy": ("направление", "направления"),
                    "research": ("вывод", "выводы"), "document": ("раздел", "разделы"),
                    "outreach": ("этап", "этапы"), "other": ("часть", "части"),
                    "неведомое": ("часть", "части")}
        for kind, (one, many) in expected.items():
            labels = picture_mod.labels_for(kind)
            self.assertEqual((labels["block"], labels["blocks"]), (one, many), kind)
        picture = picture_mod.normalize({"result_kind": "неведомое", "headline": "…"})
        self.assertEqual(picture["result_kind"], "other")
        self.assertEqual(picture["labels"]["blocks"], "части")

    # --- усечение ----------------------------------------------------------
    def test_05_truncation_and_limits(self):
        blocks = [{"id": "b%d" % i, "title": "Блок %d" % i, "function": "ф" * 400}
                  for i in range(1, 31)]
        decisions = [{"text": "Решение %d" % i} for i in range(1, 16)]
        files = [{"title": "Файл %d" % i, "path": "C:/Team/cafe/f%d.md" % i}
                 for i in range(1, 7)]
        picture = picture_mod.normalize({"headline": "г" * 300, "summary_md": "с" * 1600,
                                         "blocks": blocks, "decisions": decisions,
                                         "key_files": files})
        self.assertEqual(len(picture["blocks"]), 24)
        self.assertEqual(len(picture["decisions"]), 12)
        self.assertEqual(len(picture["key_files"]), 5)
        self.assertLessEqual(len(picture["headline"]), 240)
        self.assertLessEqual(len(picture["summary_md"]), 1500)
        self.assertLessEqual(len(picture["blocks"][0]["function"]), 300)
        self.assertTrue(picture["blocks"][0]["function"].endswith("…"))
        self.assertTrue(picture["truncated"])
        self.assertEqual(set(picture["truncated_fields"]),
                         {"blocks", "decisions", "key_files", "headline", "summary"})

    def test_06_normalize_is_idempotent(self):
        once = picture_mod.normalize(picture_block())
        twice = picture_mod.normalize(once)
        for key in ("present", "result_kind", "headline", "summary_md", "blocks",
                    "edges", "decisions", "key_files"):
            self.assertEqual(once[key], twice[key], key)
        self.assertEqual(once["labels"], twice["labels"])

    # --- версия ------------------------------------------------------------
    def test_07_version_counts_distinct_pictures(self):
        root_id = self._root("Версия картины")
        self._post(root_id, picture_block())
        first = picture_mod.view(self.cfg, ROOM, root_id)
        self._post(root_id, picture_block())          # тот же блок ещё раз
        again = picture_mod.view(self.cfg, ROOM, root_id)
        self.assertEqual(first["version"], 1)
        self.assertEqual(again["version"], 1)
        changed = picture_block(version=None,
                                headline="Витрина пересобрана после замечания")
        self._post(root_id, changed)
        third = picture_mod.view(self.cfg, ROOM, root_id)
        self.assertEqual(third["version"], 2)
        self.assertIn("пересобрана", third["headline"])
        self._post(root_id, changed)                  # повтор новой картинки
        self.assertEqual(picture_mod.view(self.cfg, ROOM, root_id)["version"], 2)

    # --- чистота главных файлов ---------------------------------------------
    def test_08_key_files_purity(self):
        purity_mod.clear_cache()
        clean = self._file("w33-pic-clean.md", CLEAN_TEXT)
        dirty = self._file("w33-pic-dirty.md", DIRTY_TEXT)
        outside = Path(self.sb.root).parent / "w33-pic-outside.md"
        outside.write_text("TODO вне каталогов\n", encoding="utf-8")
        try:
            root_id = self._root("Чистота файлов")
            block = picture_block(key_files=[
                {"title": "ТЗ", "path": str(clean), "kind": "file"},
                {"title": "Свод", "path": str(dirty), "kind": "file"},
                {"title": "Папка", "path": str(self.files), "kind": "folder"},
                {"title": "Вне", "path": str(outside), "kind": "file"},
                {"title": "Пятый", "path": str(clean), "kind": "file"},
            ])
            self._post(root_id, block)
            picture = picture_mod.view(self.cfg, ROOM, root_id)
            picture_mod.mark_key_files(self.cfg, ROOM, picture)
            files = picture["key_files"]
            self.assertTrue(files[0]["clean"])
            self.assertFalse(files[1]["clean"])
            self.assertTrue(files[1]["issues"])
            self.assertIsNone(files[2]["clean"])       # папка не проверяется
            self.assertIsNone(files[3]["clean"])       # вне разрешённых каталогов
            self.assertIn("вне разрешённых каталогов", files[3]["issues"][0])
            self.assertGreater(files[0]["size"], 0)
        finally:
            outside.unlink(missing_ok=True)

    def test_09_files_check_route_function(self):
        clean = self._file("w33-check-clean.md", CLEAN_TEXT)
        dirty = self._file("w33-check-dirty.md", DIRTY_TEXT)
        result = picture_mod.files_check(self.cfg, ROOM, paths=[str(clean), str(dirty)])
        self.assertEqual(result["checked"], 2)
        self.assertEqual(result["clean"], 1)
        self.assertEqual(result["dirty"], 1)
        self.assertEqual(result["unchecked"], 0)

    # --- регистрация и тексты ------------------------------------------------
    def test_10_routes_actions_and_texts(self):
        from server.app_common import ACTION_ALLOWED
        self.assertIn("picture_request", ACTION_ALLOWED)
        pairs = [(method, pattern.pattern) for method, pattern, _h in app_mod.ROUTES]
        self.assertIn(("GET", "/api/requests/(?P<rid>t_[A-Za-z0-9_]+)/picture"), pairs)
        self.assertIn(("GET", "/api/requests/(?P<rid>t_[A-Za-z0-9_]+)/files-check"), pairs)
        self.assertEqual(len(pairs), len(set(pairs)), "дубли маршрутов")
        for name in ("h_picture_get", "h_files_check", "_picture_view", "_picture_action"):
            self.assertTrue(hasattr(app_mod.App, name), name)
        prompt = picture_mod.BUILD_PICTURE_PROMPT
        self.assertIn("не повторяй", prompt)
        self.assertIn("picture", prompt)
        for word in ("запрос", "демо"):
            self.assertNotIn(word, prompt.lower())
            self.assertNotIn(word, contract_mod.SECTION_TEXT.lower())
        for needle in ("предложил агент", "todo", "result_kind", "журнал", "ничего молча"):
            self.assertIn(needle, contract_mod.SECTION_TEXT.lower())


# ---------------------------------------------------------------- живой HTTP
PORT = 8910


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.6)
        return sock.connect_ex(("127.0.0.1", port)) != 0


class LivePictureHttpTest(unittest.TestCase):
    """Живой сервер песочницы (порт 8910): картина, файлы, «Собрать картину»."""

    @classmethod
    def setUpClass(cls):
        if not _port_free(PORT):
            raise unittest.SkipTest("порт %d занят — живая проба не запускается" % PORT)
        cls.sb = Sandbox().__enter__()
        cls.cfg = cls.sb.cfg
        cls.cfg.port = PORT
        cls.real_before = cls.sb.snapshot_real()
        cls.sim = SimAgents(cls.sb)
        import server.rooms as rooms_mod
        cls.room = rooms_mod.create_room(cls.cfg, {
            "title": "Кофейня у парка", "orchestrator": "team-director",
            "members": [{"profile": "team-ops", "role": "worker", "label": "Оператор"}]})
        cls.room_id = str(cls.room.get("id"))
        cls.files = Path(cls.cfg.allowed_roots[0])
        cls.files.mkdir(parents=True, exist_ok=True)
        cls.server = app_mod.create_app(cls.cfg, start_watcher=False, port=PORT)
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      kwargs={"poll_interval": 0.1}, daemon=True)
        cls.thread.start()
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                cls.http("GET", "/api/health")
                break
            except (urllib.error.URLError, OSError):
                time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.server.shutdown()
            cls.server.server_close()
        except Exception:                     # noqa: BLE001
            pass
        try:
            cls.sb.assert_real_untouched(cls.real_before)
        finally:
            cls.sb.__exit__(None, None, None)

    @classmethod
    def http(cls, method: str, path: str, payload_data=None) -> tuple:
        data = (json.dumps(payload_data, ensure_ascii=False).encode("utf-8")
                if payload_data is not None else None)
        request = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, path), data=data,
                                         method=method,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                return exc.code, json.loads(raw)
            except ValueError:
                return exc.code, {"raw": raw}

    def _root(self, title: str) -> str:
        root_id = self.sim.card(title, "team-director", status="todo",
                                tenant="room:%s" % self.room_id, body="Собрать витрину")
        registry_mod.add_request(self.cfg, self.room_id, {
            "root_id": root_id, "slug": "r-live-pic-%s" % root_id[2:], "title": title,
            "text": "Собрать витрину", "created_at": 1,
            "critic": False, "mode": "auto", "extra_cards": [],
        })
        return root_id

    def _fake_feedback(self, with_sender: bool = True) -> tuple:
        module = types.ModuleType("server.svod_feedback")
        calls: list = []
        if with_sender:
            def send_to_lead(rid, text, anchor=None, intent="feedback"):
                calls.append({"rid": rid, "text": text, "anchor": anchor, "intent": intent})
                return {"ok": True, "id": "fb_test"}
            module.send_to_lead = send_to_lead
        return module, calls

    # --- живая ручка ------------------------------------------------------
    def test_01_picture_route_and_detail(self):
        root_id = self._root("Живая картина")
        clean = self.files / "w33-live-clean.md"
        clean.write_text(CLEAN_TEXT, encoding="utf-8")
        self.sim.comment(root_id, "team-director",
                         comment_text(picture_block(key_files=[
                             {"title": "Открыть ТЗ", "path": str(clean), "kind": "file"}])))

        status, body = self.http("GET", "/api/requests/%s/picture" % root_id)
        self.assertEqual(status, 200, body)
        picture = body["picture"]
        self.assertTrue(picture["present"])
        self.assertEqual(len(picture["blocks"]), 2)
        self.assertEqual(body["root_id"], root_id)

        status, detail = self.http("GET", "/api/requests/%s" % root_id)
        self.assertEqual(status, 200, detail)
        self.assertIn("picture", detail)
        self.assertTrue(detail["picture"]["present"])
        self.assertEqual(detail["picture"]["labels"]["blocks"], "блоки")
        self.assertTrue(detail["picture"]["key_files"][0]["clean"])

    def test_02_files_check_route(self):
        root_id = self._root("Живая проверка файлов")
        clean = self.files / "w33-live-check.md"
        clean.write_text(CLEAN_TEXT, encoding="utf-8")
        dirty = self.files / "w33-live-dirty.md"
        dirty.write_text(DIRTY_TEXT, encoding="utf-8")
        self.sim.comment(root_id, "team-director",
                         comment_text(picture_block(key_files=[
                             {"title": "ТЗ", "path": str(clean), "kind": "file"},
                             {"title": "Свод", "path": str(dirty), "kind": "file"}])))
        status, body = self.http("GET", "/api/requests/%s/files-check" % root_id)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["checked"], 2)
        self.assertEqual(body["clean"], 1)
        self.assertEqual(body["dirty"], 1)
        self.assertEqual(len(body["items"]), 2)
        status, body2 = self.http(
            "GET", "/api/requests/%s/files-check" % root_id + "?path=" + urllib.parse.quote(str(clean)))
        self.assertEqual(status, 200, body2)
        self.assertEqual(body2["checked"], 1)
        self.assertTrue(body2["items"][0]["clean"])

    def test_03_picture_request_through_k3(self):
        root_id = self._root("Собрать картину по кнопке")
        module, calls = self._fake_feedback(True)
        import server
        with mock.patch.dict(sys.modules, {"server.svod_feedback": module}):
            with mock.patch.object(server, "svod_feedback", module, create=True):
                status, body = self.http("POST", "/api/requests/%s/actions" % root_id,
                                         {"action": "picture_request"})
                self.assertEqual(status, 200, body)
                self.assertTrue(body["sent"])
                self.assertEqual(body["via"], "svod_feedback")
                self.assertFalse(body["duplicate"])
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0]["intent"], "build_picture")
                self.assertIn("не повторяй", calls[0]["text"])
                self.assertIsNone(calls[0]["anchor"])
                status, again = self.http("POST", "/api/requests/%s/actions" % root_id,
                                          {"action": "picture_request"})
                self.assertEqual(status, 200, again)
                self.assertTrue(again["duplicate"])
                self.assertFalse(again["sent"])
                self.assertEqual(len(calls), 1, "повтор в окне 60 с не шлёт второе сообщение")

    def test_04_picture_request_without_k3_is_honest(self):
        """W33 P2-2: без механизма K3 просьба НЕ уходит «запасным» комментарием.

        Поведение сознательно изменено: раньше при отсутствии `send_to_lead` текст
        писался обычным комментарием от человека — без «ждёт руководителя» и без
        пробуждения, то есть человек думал, что просьба ушла по правилам K3.
        Теперь ответ честный: не отправлено, причина словами, в карточке ничего.
        """
        root_id = self._root("Собрать картину без механизма K3")
        module, _calls = self._fake_feedback(False)   # модуль есть, функции нет
        import server
        with mock.patch.dict(sys.modules, {"server.svod_feedback": module}):
            with mock.patch.object(server, "svod_feedback", module, create=True):
                status, body = self.http("POST", "/api/requests/%s/actions" % root_id,
                                         {"action": "picture_request", "force": True})
        self.assertEqual(status, 200, body)
        self.assertFalse(body["sent"], body)
        self.assertEqual(body["via"], "none")
        self.assertIn("не отправлен", body["message"].lower())
        rows = self.sb.rows("SELECT body FROM task_comments WHERE task_id=? AND author='mikhail'",
                            (root_id,))
        self.assertFalse(rows, "запасного пути нет: комментарий от человека не пишется")
        status, missing = self.http("POST", "/api/requests/t_00000000/actions",
                                    {"action": "picture_request"})
        self.assertEqual(status, 404, missing)

    def test_06_old_task_without_picture_still_works(self):
        root_id = self._root("Старая задача без картины")
        self.sim.comment(root_id, "team-director",
                         "[Руководитель · свод]\nСвод текстом: два решения и шаги.")
        status, detail = self.http("GET", "/api/requests/%s" % root_id)
        self.assertEqual(status, 200, detail)
        self.assertIn("picture", detail)
        self.assertFalse(detail["picture"]["present"])
        self.assertEqual(detail["picture"]["blocks"], [])
        self.assertEqual(detail["picture"]["labels"], {"block": "часть", "blocks": "части"})
        self.assertIsInstance(detail.get("synthesis", {}), dict)
        status, body = self.http("GET", "/api/requests/%s/picture" % root_id)
        self.assertEqual(status, 200, body)
        self.assertFalse(body["picture"]["present"])

    def test_05_text_has_no_forbidden_words(self):
        for text in (picture_mod.BUILD_PICTURE_PROMPT, contract_mod.SECTION_TEXT,
                     json.dumps(picture_mod.request_text(
                         {"present": True, "blocks": [1], "decisions": [], "key_files": [],
                          "version": 2}), ensure_ascii=False)):
            self.assertNotIn("запрос", text.lower())


if __name__ == "__main__":                          # pragma: no cover
    unittest.main()
