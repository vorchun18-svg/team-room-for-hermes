# -*- coding: utf-8 -*-
"""W35-C — мок нового контракта отчёта по результату (волна 35, Д85).

Пока пакет B (сервер) не готов, клиент проверяется на копии боевых данных:
этот скрипт стоит МЕЖДУ браузером и dev-сервером и подменяет только отчёт.

    python tools/mock_w35_report.py --port 9216 --upstream http://127.0.0.1:9215

Что подменяется (контракт из docs/WAVE35-RULES.md, пакет B):

* ``GET  /api/requests/{id}/report`` →
  ``{state: ready|ask|none, source, report, question, why, explain}``;
* ``POST /api/requests/{id}/actions`` —
  ``report_build {}`` (в состоянии ask НЕ строит, возвращает вопрос),
  ``report_set_source {kind,label,path}``, ``report_ask_answer {text}``;
* ``GET  /api/requests/{id}`` — в деталь добавляется ``spec.result``
  (строка «Что будет результатом») и ``picture.key_files``.

Остальное — прозрачный прокси к dev-серверу. Локальные вызовы идут мимо
системного прокси (``ProxyHandler({})``): иначе на этом ПК приходит ложный 502.

Учебные id нейтральные: ``t_cafe0001`` — готовый отчёт, ``t_laundry01`` —
состояние ask. Мок подменяет отчёт у ЛЮБОЙ задачи (это демо-стенд), поэтому
живые id не нужны. Данные вымышленные (кофейня/химчистка/грузоперевозки),
модели не вызываются.
"""
from __future__ import annotations

import argparse
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, ProxyHandler

OPENER = build_opener(ProxyHandler({}))

READY_RID = "t_cafe0001"
ASK_RID = "t_laundry01"

FILE_PATH = "C:/RoomData/materials/Кофейня — меню и план закупок.md"

_REPORT = re.compile(r"^/api/requests/([A-Za-z0-9_.-]{1,64})/report$")
_ACTION = re.compile(r"^/api/requests/([A-Za-z0-9_.-]{1,64})/actions$")
_DETAIL = re.compile(r"^/api/requests/([A-Za-z0-9_.-]{1,64})$")
_SPEC = re.compile(r"^/api/requests/([A-Za-z0-9_.-]{1,64})/spec$")

STATE: dict[str, dict] = {}


def _tabs() -> list[dict]:
    """Вкладки результата + нарочно процессные: клиент обязан их не рисовать."""
    return [
        {"title": "Что получилось", "blocks": [
            {"type": "callout", "tone": "success", "title": "Результат собран",
             "md": "Меню кофейни сведено в один документ: напитки, десерты и закупки."},
            {"type": "text", "md": "**Итог:** меню версии 2 и план закупок для кофейни "
                                   "с разделами, позициями и критериями готовности."},
        ]},
        {"title": "Требования и условия", "blocks": [
            {"type": "table", "title": "Что из чего следует", "sortable": True,
             "columns": [{"key": "part", "label": "Часть"},
                         {"key": "from", "label": "Из чего следует"}],
             "rows": [{"part": "Раздел «Напитки»", "from": "Меню v2, раздел 2"},
                      {"part": "План закупок", "from": "Меню v2, раздел 4"}]},
        ]},
        {"title": "На что обратить внимание", "blocks": [
            {"type": "checklist", "items": [
                {"text": "Интерфейс под сенсор: крупные кнопки под планшет", "done": False},
                {"text": "Единый номер версии во всех итоговых файлах", "done": False},
            ]},
        ]},
        # Ниже — ход работы: этих вкладок на экране быть не должно (Д85).
        {"title": "Решения", "blocks": [{"type": "text", "md": "Решение 1."}]},
        {"title": "Этапы", "blocks": [{"type": "text", "md": "Этап 1."}]},
        {"title": "Кто чем занят", "blocks": [{"type": "text", "md": "Исполнитель."}]},
        {"title": "Вопросы", "blocks": [{"type": "text", "md": "Вопрос."}]},
        {"title": "Ход работы", "blocks": [{"type": "text", "md": "Совещание."}]},
        {"title": "Файлы-процесс", "blocks": [{"type": "text", "md": "Логи."}]},
    ]


def _spec(title: str, tabs: list[dict]) -> dict:
    return {"version": 1, "title": title,
            "subtitle": "Собран приложением по результату · модели не вызывались",
            "blocks": [{"type": "tabs", "tabs": tabs}]}


def _report(title: str, source: dict) -> dict:
    tabs = _tabs()
    src_kind = source.get("kind") or "spec"
    return {
        "id": "w35c-" + str(abs(hash(title)) % 100000),
        "title": title,
        "tabs": tabs,
        "spec": _spec(title, tabs),
        "source": "built",
        "built_from": {"kind": src_kind,
                       "label": source.get("label") or "Строка ТЗ",
                       "path": source.get("path"), "hash": "mock-w35-c",
                       # W35-fix2: файл с черновыми пометками — клиент показывает
                       # мелкую метку; у строки ТЗ/свода чистота не применима.
                       "clean": False if src_kind == "file" else None},
    }


def ready_payload(rid: str, source: dict | None = None) -> dict:
    if source is not None:
        STATE[rid] = source
    src = source or STATE.get(rid) or {
        "kind": "file",
        "label": "Кофейня — меню и план закупок.md",
        "path": FILE_PATH,
    }
    title = "Отчёт по результату: меню и план закупок кофейни"
    return {"state": "ready", "source": src, "report": _report(title, src),
            "question": None, "why": "Источник выбран по строке «Что будет результатом».",
            "explain": ""}


def ask_payload(rid: str) -> dict:
    return {
        "state": "ask", "source": None, "report": None,
        "question": {
            "text": "В ТЗ этой задачи не указано, что считать результатом.",
            "candidates": [
                {"kind": "spec", "label": "Строка ТЗ", "path": None},
                {"kind": "svod", "label": "Итоговый свод", "path": None},
                {"kind": "file", "label": "Меню и план закупок кофейни", "path": FILE_PATH},
            ],
        },
        "why": "Отчёт по ходу работы не строится.",
        "explain": "",
    }


def none_payload(rid: str) -> dict:
    return {"state": "none", "source": None, "report": None, "question": None,
            "why": "Результат ещё не зафиксирован.", "explain": ""}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    upstream = "http://127.0.0.1:9215"

    # ── служебное ────────────────────────────────────────────────────────
    def log_message(self, fmt, *args):  # noqa: A003 — имя из stdlib
        print("[mock-w35] " + (fmt % args), flush=True)

    def _send(self, code: int, data: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _forward(self):
        path = urlsplit(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {}
        for name, value in self.headers.items():
            if name.lower() in ("host", "connection", "content-length", "accept-encoding"):
                continue
            headers[name] = value
        req = Request(self.upstream + self.path, data=body, headers=headers,
                      method=self.command)
        try:
            resp = OPENER.open(req, timeout=60)
            code, raw = resp.status, resp.read()
            ctype = resp.headers.get("Content-Type", "application/octet-stream")
        except HTTPError as exc:
            code, raw = exc.code, exc.read()
            ctype = exc.headers.get("Content-Type", "application/json")
        except Exception as exc:  # noqa: BLE001 — прокси обязан ответить словами
            self._json(502, {"error": {"code": "mock_upstream",
                                       "message": "dev-сервер не ответил: %s" % exc}})
            return

        if self.command == "GET":
            m = _DETAIL.match(path)
            if m:
                # Мок — демо-стенд: подменяет отчёт/ТЗ у любой существующей
                # задачи; «нет результата» — только у учебного ASK_RID.
                raw = inject_detail(raw, missing=(m.group(1) == ASK_RID))
            sm = _SPEC.match(path)
            if sm:
                raw = inject_spec(raw)
        self._send(code, raw, ctype)

    # ── GET ──────────────────────────────────────────────────────────────
    def do_GET(self):  # noqa: N802 — имя из stdlib
        path = urlsplit(self.path).path
        m = _REPORT.match(path)
        if m:
            rid = m.group(1)
            if rid in STATE:
                self._json(200, ready_payload(rid))
            elif rid == ASK_RID:
                self._json(200, ask_payload(rid))
            else:
                self._json(200, ready_payload(rid))
            return
        if path == "/__mock/state":
            self._json(200, {"ask": ASK_RID, "ready": READY_RID})
            return
        self._forward()

    # ── POST ─────────────────────────────────────────────────────────────
    def do_POST(self):  # noqa: N802 — имя из stdlib
        path = urlsplit(self.path).path
        m = _ACTION.match(path)
        if not m:
            self._forward()
            return
        rid = m.group(1)
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception:  # noqa: BLE001
            self._json(400, {"error": {"code": "bad_json", "message": "тело не JSON"}})
            return
        action = str(body.get("action") or "")

        if action == "report_build":
            if rid == ASK_RID and rid not in STATE:
                # Контракт: в состоянии ask сборка НЕ идёт, возвращается вопрос.
                self._json(200, {"ok": True, "state": "ask",
                                 "question": ask_payload(rid)["question"]})
            else:
                self._json(200, {"ok": True, "state": "ready",
                                 "report": ready_payload(rid)["report"]})
            return

        if action == "report_set_source":
            src = {"kind": str(body.get("kind") or "spec"),
                   "label": str(body.get("label") or "Строка ТЗ"),
                   "path": body.get("path")}
            self._json(200, {"ok": True, "state": "ready", "source": src,
                             "report": ready_payload(rid, src)["report"]})
            return

        if action == "report_ask_answer":
            text = str(body.get("text") or "").strip()[:80]
            src = {"kind": "spec", "label": "Сказано человеком: " + (text or "результат"),
                   "path": None}
            self._json(200, {"ok": True, "state": "ready", "source": src,
                             "report": ready_payload(rid, src)["report"]})
            return

        self._forward()


def inject_spec(raw: bytes) -> bytes:
    """Полное ТЗ: та же строка результата, что и в детали (для наглядности)."""
    try:
        box = json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return raw
    spec = box.get("spec") if isinstance(box, dict) and isinstance(box.get("spec"), dict) else box
    if not isinstance(spec, dict):
        return raw
    spec["result"] = {"kind": "document",
                      "what": "Меню кофейни и план закупок: разделы, позиции, критерии",
                      "path": FILE_PATH, "status": "proposed"}
    spec["result_missing"] = False
    return json.dumps(box, ensure_ascii=False).encode("utf-8")


def inject_detail(raw: bytes, missing: bool) -> bytes:
    """Добавить в деталь строку результата и главные файлы (только для мока)."""
    try:
        detail = json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001 — не наша форма, отдаём как есть
        return raw
    if not isinstance(detail, dict):
        return raw
    if not (detail.get("id") or detail.get("root_id")):
        return raw  # это ошибка/чужая форма — не притворяемся деталью
    spec = detail.get("spec")
    if isinstance(spec, dict):
        if missing:
            spec.pop("result", None)
            spec["result_missing"] = True
        else:
            spec["result"] = {"kind": "document",
                              "what": "Меню кофейни и план закупок: разделы, позиции, критерии",
                              "path": FILE_PATH, "status": "proposed"}
            spec["result_missing"] = False
    if not missing:
        pic = detail.get("picture")
        if not isinstance(pic, dict):
            pic = {}
            detail["picture"] = pic
        if not pic.get("key_files"):
            pic["key_files"] = [{"kind": "file", "title": "Меню и план закупок кофейни",
                                 "path": FILE_PATH, "clean": False}]
    return json.dumps(detail, ensure_ascii=False).encode("utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Мок отчёта по результату (W35-C)")
    parser.add_argument("--port", type=int, default=9316)
    parser.add_argument("--upstream", default="http://127.0.0.1:9315")
    args = parser.parse_args()
    Handler.upstream = args.upstream.rstrip("/")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    print("[mock-w35] http://127.0.0.1:%d → %s" % (args.port, Handler.upstream), flush=True)
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
