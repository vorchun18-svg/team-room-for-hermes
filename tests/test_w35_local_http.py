# -*- coding: utf-8 -*-
"""Д86 (волна 35): общий помощник локальных HTTP-запросов против системного прокси.

На рабочем ПК `urllib.request.urlopen` к 127.0.0.1 уходит в системный прокси и
даёт ложные 502. Здесь проверяем `tools/local_http.py`: при выставленном
`http_proxy` на МЁРТВЫЙ порт помощник всё равно достаёт локальный тестовый
сервер, отдаёт код и тело на 4xx/5xx (без исключения), а `urlopen` сохраняет
прежний контракт `urllib` (контекстный менеджер, `HTTPError` на 404).

    python -m unittest tests.test_w35_local_http -v
"""
from __future__ import annotations

import json
import os
import sys
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

# Мёртвый прокси в окружении — ДО импорта помощника: он обязан его игнорировать.
# Запоминаем прежние значения и возвращаем их сразу после импорта: иначе этот
# модуль отравляет окружение всему прогону (тесты живого HTTP начинают ходить
# через мёртвый прокси и падают «connection refused»).
_PROXY_NAMES = ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY",
                "all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY")
_SAVED_ENV = {name: os.environ.get(name) for name in _PROXY_NAMES}
for _name in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
    os.environ[_name] = "http://127.0.0.1:1"
for _name in ("no_proxy", "NO_PROXY"):
    os.environ.pop(_name, None)

import local_http  # noqa: E402

for _name, _value in _SAVED_ENV.items():
    if _value is None:
        os.environ.pop(_name, None)
    else:
        os.environ[_name] = _value


class _Handler(BaseHTTPRequestHandler):
    """Маленький локальный сервер: здоровье, 404, эхо POST."""

    def log_message(self, *args):  # тишина в выводе тестов
        pass

    def _reply(self, code: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):  # noqa: N802 - имя задаёт http.server
        if self.path == "/api/health":
            self._reply(200, {"ok": True, "port": self.server.server_address[1]})
        elif self.path == "/api/missing":
            self._reply(404, {"error": "нет такой задачи"})
        else:
            self._reply(500, {"error": "сбой сервера"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace") if length else "{}"
        try:
            body = json.loads(raw or "{}")
        except ValueError:
            body = {"raw": raw}
        self._reply(201, {"echo": body})


class LocalHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05})
        cls.thread.daemon = True
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def test_get_works_with_dead_proxy(self):
        reply = local_http.get(self.base + "/api/health", timeout=5)
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.json().get("ok"), True)
        self.assertIn("port", reply.json())

    def test_json_helper_returns_code_and_object(self):
        status, data = local_http.json(self.base + "/api/health", timeout=5)
        self.assertEqual(status, 200)
        self.assertEqual(data.get("ok"), True)

    def test_post_json_echo(self):
        reply = local_http.post(self.base + "/api/tasks", json_body={"title": "Задача"}, timeout=5)
        self.assertEqual(reply.status, 201)
        self.assertEqual(reply.json()["echo"]["title"], "Задача")

    def test_4xx_is_code_and_body_not_exception(self):
        reply = local_http.get(self.base + "/api/missing", timeout=5)
        self.assertEqual(reply.status, 404)
        self.assertEqual(reply.code, 404)
        self.assertIn("нет такой задачи", reply.text)
        status, data = local_http.json(self.base + "/api/missing", timeout=5)
        self.assertEqual(status, 404)
        self.assertEqual(data.get("error"), "нет такой задачи")

    def test_5xx_is_code_and_body_not_exception(self):
        reply = local_http.get(self.base + "/api/boom", timeout=5)
        self.assertEqual(reply.status, 500)
        self.assertIn("сбой сервера", reply.text)

    def test_urlopen_keeps_urllib_contract(self):
        # Совместимая замена: with, .status, .read(); 404 — по-прежнему HTTPError.
        with local_http.urlopen(self.base + "/api/health", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(json.loads(resp.read().decode("utf-8")).get("ok"), True)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            local_http.urlopen(self.base + "/api/missing", timeout=5)
        self.assertEqual(caught.exception.code, 404)
        try:
            self.assertIn("нет такой задачи", caught.exception.read().decode("utf-8"))
        finally:
            caught.exception.close()


if __name__ == "__main__":
    unittest.main()
