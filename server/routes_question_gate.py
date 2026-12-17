"""HTTP-маршруты привратника вопросов (волна 38, K3, Д119 + Д101).

* ``POST /api/requests/{rid}/questions/{qid}/reopen`` — «вернуть»: снять
  авто-закрытие вопроса (ответ владельца больше не считается ответом на него).
* ``POST /api/requests/{rid}/questions/{qid}/confirm-close`` — подтвердить
  подсказку «похоже, ответ уже дан — закрыть?».

Остальные поля (``questions_open``, ``questions_closed_auto``,
``questions_returned``) отдаёт обычный ``GET /api/requests/{rid}`` —
их добавляет ``server/question_gate.py::attach`` через ``questions.shape``.
"""
from __future__ import annotations

import re

try:  # пакетный и «плоский» импорт
    from .app_common import err
except ImportError:  # pragma: no cover
    from app_common import err  # type: ignore

_QID = r"[A-Za-z0-9_\-]{1,64}"

ROUTES = [
    ("POST", r"/api/requests/(?P<rid>t_[A-Za-z0-9_]+)/questions/(?P<qid>" + _QID + r")/reopen",
     "h_question_reopen"),
    ("POST", r"/api/requests/(?P<rid>t_[A-Za-z0-9_]+)/questions/(?P<qid>" + _QID + r")/confirm-close",
     "h_question_confirm_close"),
]


class QuestionGateRoutes:
    """Обработчики ``App`` для кнопок привратника вопросов."""

    def _question_gate_view(self, room: dict, rid: str, detail: dict) -> None:
        """K3: переоценка вопросов после новой версии ТЗ/свода (без моделей)."""
        if not isinstance(detail, dict):
            return
        try:
            self.mod("question_gate").reassess_detail(self.cfg, room, rid, detail)
        except Exception as exc:        # noqa: BLE001 - переоценка вторична для страницы
            self.log.warning("привратник вопросов: переоценка %s: %s" % (rid, exc))

    def _qgate_question_exists(self, room: dict, rec: dict, rid: str, qid: str) -> bool:
        """Есть ли вопрос в детали задачи (открытый, скрытый или авто-закрытый)."""
        detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"),
                              rec.get("answers"))
        pools = [detail.get("open_questions"), detail.get("hidden_duplicate_questions"),
                 detail.get("questions_open"), detail.get("questions_closed_auto"),
                 detail.get("questions_returned")]
        for pool in pools:
            for item in pool or []:
                if isinstance(item, dict) and str(item.get("id") or "") == qid:
                    return True
        return False

    def h_question_reopen(self, query, body, rid, qid):
        qid = str(qid or "").strip()
        if not re.fullmatch(_QID, qid):
            raise err(400, "Некорректный id вопроса", field="question_id", value=qid[:80])
        room, rec = self._find_record(rid)
        if room.get("archived"):
            raise err(409, "Комната в архиве — верните её из архива", room=room.get("id"))
        self._qgate_question_exists(room, rec, rid, qid) or err(
            404, "Вопрос не найден", question_id=qid)
        with self.engine():
            result = self.call("question_gate", "reopen", ((self.cfg, room, rid, qid), {})) or {}
        payload = {"ok": True, "action": "reopen", "question_id": qid,
                   "reopened": bool(result.get("reopened")),
                   "closed_by": result.get("closed_by"),
                   "message": ("Вопрос снова открыт." if result.get("reopened")
                               else "Вопрос уже открыт.")}
        return 200, payload, {"Cache-Control": "no-store"}

    def h_question_confirm_close(self, query, body, rid, qid):
        qid = str(qid or "").strip()
        if not re.fullmatch(_QID, qid):
            raise err(400, "Некорректный id вопроса", field="question_id", value=qid[:80])
        room, rec = self._find_record(rid)
        if room.get("archived"):
            raise err(409, "Комната в архиве — верните её из архива", room=room.get("id"))
        self._qgate_question_exists(room, rec, rid, qid) or err(
            404, "Вопрос не найден", question_id=qid)
        body = body if isinstance(body, dict) else {}
        with self.engine():
            result = self.call("question_gate", "confirm_close",
                               ((self.cfg, room, rid, qid), {
                                   "message_id": body.get("message_id"),
                                   "answer_id": body.get("answer_id"),
                                   "excerpt": body.get("excerpt")})) or {}
        payload = {"ok": True, "action": "confirm_close", "question_id": qid,
                   "confirmed": bool(result.get("confirmed")),
                   "closed": result.get("closed"),
                   "message": ("Вопрос закрыт: ответ учтён." if result.get("confirmed")
                               else "Подсказки закрыть вопрос уже нет.")}
        return 200, payload, {"Cache-Control": "no-store"}


def install_question_gate_routes(app_cls, routes: list) -> None:
    """Подключить методы к ``App`` и добавить строки в ``ROUTES``."""
    for name, value in vars(QuestionGateRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        setattr(app_cls, name, value)
    for method, pattern, handler in ROUTES:
        routes.append((method, re.compile(pattern), handler))
