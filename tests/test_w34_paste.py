"""Тесты вставки из буфера (W34-D2, Д82): модуль и маршрут K4.

Нейтральные фикстуры (кофейня/химчистка), песочница ``Sandbox``: настоящая
доска и живые данные не трогаются. Физический буфер Windows здесь не
проверяется — только серверная часть; клиентская имитация в ``tests/w34d2*.mjs``.
"""
from __future__ import annotations

import base64
import http.client
import json
import sys
import threading
import time
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from server import attachments_paste as ap            # noqa: E402
from tests.helpers import Sandbox                     # noqa: E402

#: Настоящий маленький PNG (1×1, нейтральный серый пиксель).
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9"
    "awAAAABJRU5ErkJggg==")


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


class PasteModuleTest(unittest.TestCase):
    """Разбор, проверки, имя и каталог — без HTTP."""

    def setUp(self) -> None:
        import tempfile
        self.tmp = tempfile.TemporaryDirectory(prefix="w34d2-")
        self.data = Path(self.tmp.name) / "data"
        self.data.mkdir(parents=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_png_saved_as_screenshot_in_room_day_folder(self) -> None:
        out = ap.save(self.data, "cafe", b64(PNG), name="", mime="image/png", rid="t_1")
        self.assertTrue(out["ok"])
        self.assertEqual(out["kind"], "image")
        self.assertEqual(out["mime"], "image/png")
        self.assertGreater(out["size"], 0)
        self.assertRegex(out["name"], r"^скриншот-\d{4}-\d{2}-\d{2}-\d{6}\.png$")
        path = Path(out["path"])
        self.assertTrue(path.exists())
        self.assertEqual(path.parent.parent.parent, (self.data / "attachments").resolve())
        self.assertEqual(path.parent.parent.name, "cafe")
        self.assertEqual(path.read_bytes(), PNG)

    def test_file_keeps_name_and_kind(self) -> None:
        text = "Смена: кофейня, 3 бариста, открытие 08:00\n".encode("utf-8")
        out = ap.save(self.data, "laundry", b64(text), name="смена утро.txt", mime="text/plain")
        self.assertEqual(out["kind"], "file")
        self.assertEqual(out["name"], "смена утро.txt")
        self.assertEqual(Path(out["path"]).read_text(encoding="utf-8"), text.decode())

    def test_png_declared_as_text_is_rejected(self) -> None:
        with self.assertRaises(ap.PasteError) as ctx:
            ap.save(self.data, "cafe", b64(PNG), name="смета.txt", mime="text/plain")
        self.assertEqual(ctx.exception.code, "type_mismatch")
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("не совпадает", ctx.exception.message)

    def test_bad_base64_and_empty(self) -> None:
        for payload, code in ((b64(b"x")[:3] + "%%%", "bad_base64"), ("", "empty")):
            with self.assertRaises(ap.PasteError) as ctx:
                ap.save(self.data, "cafe", payload, name="a.txt")
            self.assertEqual(ctx.exception.code, code)

    def test_size_limit_20_mb(self) -> None:
        big = b"\x00" * (ap.MAX_BYTES + 1)
        with self.assertRaises(ap.PasteError) as ctx:
            ap.save(self.data, "cafe", b64(big), name="big.bin")
        self.assertEqual(ctx.exception.status, 413)
        self.assertEqual(ctx.exception.code, "too_big")

    def test_dangerous_and_secret_names_rejected(self) -> None:
        html = b"<script>alert(1)</script>"
        with self.assertRaises(ap.PasteError) as ctx:
            ap.save(self.data, "cafe", b64(html), name="страница.html", mime="text/html")
        self.assertEqual(ctx.exception.code, "blocked_type")
        with self.assertRaises(ap.PasteError) as ctx2:
            ap.save(self.data, "cafe", b64(b"TOKEN=1\n"), name=".env")
        self.assertEqual(ctx2.exception.code, "secret")

    def test_duplicate_names_do_not_overwrite(self) -> None:
        first = ap.save(self.data, "freight", b64(b"one"), name="накладная.txt")
        second = ap.save(self.data, "freight", b64(b"two"), name="накладная.txt")
        self.assertNotEqual(first["path"], second["path"])
        self.assertEqual(second["name"], "накладная-2.txt")
        self.assertEqual(Path(first["path"]).read_bytes(), b"one")

    def test_concurrent_same_name_keeps_both_files(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        payloads = [bytes([i]) * 64 for i in range(1, 6)]

        def one(data):
            return ap.save(self.data, "laundry", b64(data), name="смена.txt")

        with ThreadPoolExecutor(max_workers=5) as pool:
            outs = list(pool.map(one, payloads))
        paths = {out["path"] for out in outs}
        self.assertEqual(len(paths), 5, "одновременные вставки не перезаписывают друг друга")
        self.assertEqual(sorted(Path(p).read_bytes() for p in paths), sorted(payloads))

    def test_room_name_cannot_escape_data_dir(self) -> None:
        for room in ("../evil", "a/b", "", ".."):
            with self.assertRaises(ap.PasteError):
                ap.save(self.data, room, b64(b"x"), name="a.txt")

    def test_data_url_prefix_accepted(self) -> None:
        out = ap.save(self.data, "cafe", "data:image/png;base64," + b64(PNG))
        self.assertEqual(out["kind"], "image")


class PasteRoutesTest(unittest.TestCase):
    """Маршрут подключён, политика тела и живой POST в песочнице."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._sb = Sandbox()
        cls.sb = cls._sb.__enter__()
        cls.cfg = cls.sb.cfg
        from server import app as app_mod
        cls.app_mod = app_mod
        cls.server = app_mod.create_app(cls.cfg, start_watcher=False, port=0)
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        cls._sb.__exit__(None, None, None)

    def post(self, payload: dict):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            conn.request("POST", "/api/attachments/paste",
                         body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                         headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, json.loads(raw.decode("utf-8"))
        finally:
            conn.close()

    def test_route_registered_once_and_policy(self) -> None:
        from server.routes_attach_paste import PASTE_MAX_BODY, paste_body_policy
        patterns = [(method, pattern.pattern) for method, pattern, _h in self.app_mod.ROUTES]
        self.assertEqual(len(patterns), len(set(patterns)))
        self.assertIn("/api/attachments/paste", [p for _m, p in patterns])
        self.assertEqual(paste_body_policy("/api/attachments/paste")["limit"], PASTE_MAX_BODY)
        self.assertEqual(paste_body_policy("/api/attach/preview"), {})
        self.assertEqual(self.app_mod.App.body_policy(self.app_mod.App,
                                                      "/api/attachments/paste")["limit"], PASTE_MAX_BODY)

    def test_post_png_returns_path_and_preview_serves_bytes(self) -> None:
        status, body = self.post({"room": "cafe", "rid": "t_demo", "name": "",
                                  "mime": "image/png", "data_base64": b64(PNG)})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["kind"], "image")
        path = Path(body["path"])
        self.assertTrue(path.exists())
        self.assertIn(str((Path(self.cfg.data_dir) / "attachments").resolve()), str(path.resolve()))
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            from urllib.parse import quote
            conn.request("GET", "/api/attach/file?room=cafe&path=" + quote(str(path)))
            resp = conn.getresponse()
            status = resp.status
            got = resp.read()
            self.assertEqual(status, 200, got[:300])
            self.assertEqual(resp.getheader("Content-Type", "").split(";")[0], "image/png")
            self.assertEqual(got, PNG)
        finally:
            conn.close()

    def test_post_text_file_and_human_errors(self) -> None:
        status, body = self.post({"room": "cafe", "name": "итоги.txt",
                                  "mime": "text/plain",
                                  "data_base64": b64("утро, 3 бариста".encode())})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["kind"], "file")
        status, body = self.post({"room": "cafe", "name": "x.txt", "mime": "text/plain",
                                  "data_base64": b64(PNG)})
        self.assertEqual(status, 400)
        self.assertIn("не совпадает", body["error"]["message"])
        status, body = self.post({"room": "нет-такой", "name": "a.txt",
                                  "data_base64": b64(b"x")})
        self.assertEqual(status, 404)
        status, body = self.post({"room": "", "data_base64": b64(b"x")})
        self.assertEqual(status, 400)
        self.assertIn("комната", body["error"]["message"].lower())

    def test_post_too_big_413(self) -> None:
        big = b"\x00" * (ap.MAX_BYTES + 1)
        status, body = self.post({"room": "cafe", "name": "big.bin",
                                  "data_base64": b64(big)})
        self.assertEqual(status, 413, body)
        self.assertIn("20 МБ", body["error"]["message"])


if __name__ == "__main__":
    unittest.main()
