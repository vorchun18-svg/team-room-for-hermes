# -*- coding: utf-8 -*-
"""W33-C2 — свод-картина и обсуждение внутри свода (волна 33, пакет C2).

Серверные пакеты S2 (`server/picture.py`, `routes_picture.py`) и S3
(`server/svod_feedback.py`, `routes_svod_feedback.py`) пишут сервер параллельно.
Клиент C2 строится по общему контракту волны 33 (K2 — картина, K3 — обсуждение),
поэтому мок обязан отдавать ровно эти формы:

* поле ``picture`` в детали задачи и ``GET /api/requests/{id}/picture`` (K2):
  ``{present, version, result_kind, labels{block,blocks}, headline, summary_md,
  blocks[{id,title,function,status,links[]}], edges[{from,to,label?}],
  decisions[{id,text}], key_files[{title,path,kind,clean,issues[]}],
  limits{blocks_max,key_files_max,decisions_max}, source}``;
* поле ``svod_feedback`` в детали и действие ``svod_feedback`` (K3):
  ``{text, attachments?, anchor?{kind,id,title}, intent?}`` → одно сообщение
  руководителю; пустое замечание без вложений — 400 с человеческим текстом;
* действие ``picture_request`` (K2) — просьба собрать картину.

Состояние живёт в памяти процесса: замечания видны до перезапуска, фикстуры не
перезаписываются. Данные вымышленные и нейтральные (кофейня, химчистка,
грузоперевозки), модели не вызываются.

    python tools/mock_server.py --port 8926
    # → #/room/cafe/request/t_a1b2c3d4   картина есть (стратегия, 5 блоков, 3 файла)
    #   #/room/cafe/request/t_9f3c2a10   картина есть (документ), «Собрать картину» не нужна
    #   #/room/cafe/request/t_5c8e4a02   картины нет → плашка «Собрать картину»
    #   #/room/cafe/request/t_605613e0   старый свод без картины и без поля
"""
from __future__ import annotations

import copy
import re
import time

#: Кто пишет замечание (страница задачи всегда от человека).
BY_YOU = "вы"

#: Виды результата → подписи блоков (K2, как в `server/picture.py`).
LABELS = {
    "code": {"block": "блок", "blocks": "блоки"},
    "strategy": {"block": "направление", "blocks": "направления"},
    "research": {"block": "вывод", "blocks": "выводы"},
    "document": {"block": "раздел", "blocks": "разделы"},
    "outreach": {"block": "этап", "blocks": "этапы"},
    "other": {"block": "часть", "blocks": "части"},
}

LIMITS = {"blocks_max": 24, "key_files_max": 5, "decisions_max": 12}

#: Картины задач песочницы. Нет ключа — картины нет (старая задача).
SEEDS = {
    "t_a1b2c3d4": {
        "version": 3,
        "result_kind": "strategy",
        "headline": "Грузоперевозки и химчистка сведены в один календарь: три направления, "
                    "два склада, один диспетчер",
        "summary_md": "Собрана картина на неделю: приём заказов, загрузка склада и выдача "
                      "готового белья идут по одному календарю. Диспетчер видит окна доставки "
                      "и не ставит две машины в один час. Спорные места — ночная смена "
                      "химчистки и запасной склад — вынесены в отдельное решение.",
        "blocks": [
            {"id": "b1", "title": "Приём заказов", "status": "done",
             "function": "Заявки кофейни и грузоперевозок попадают в один список с окнами времени",
             "links": [{"kind": "file", "title": "Список заявок", "path": "data/plan/zayavki-nedelya.md"}]},
            {"id": "b2", "title": "Загрузка склада", "status": "done",
             "function": "Остатки сверяются с заявками раз в сутки, расхождения видны утром",
             "links": []},
            {"id": "b3", "title": "Окна доставки", "status": "partial",
             "function": "Две машины на район, окна по 2 часа; третья — по договорённости",
             "links": [{"kind": "block", "title": "Загрузка склада", "ref": "b2"}]},
            {"id": "b4", "title": "Выдача готового", "status": "done",
             "function": "Клиент получает сообщение с окном выдачи и номером заказа",
             "links": []},
            {"id": "b5", "title": "Ночная смена химчистки", "status": "open",
             "function": "Решение не принято: считать ночную смену постоянной или по нагрузке",
             "links": []},
        ],
        "edges": [
            {"from": "b1", "to": "b2", "label": "сверка"},
            {"from": "b2", "to": "b3", "label": "остатки"},
            {"from": "b1", "to": "b3", "label": "заявки"},
            {"from": "b3", "to": "b4"},
        ],
        "decisions": [
            {"id": "d1", "text": "Один диспетчер на оба направления, смена с 8 до 20"},
            {"id": "d2", "text": "Запасной склад не держим: резерв — неделя у партнёра"},
            {"id": "d3", "text": "Окна доставки — по 2 часа, третья машина по договорённости"},
        ],
        "key_files": [
            {"title": "Календарь недели", "path": "data/plan/kalendar-nedelya.md", "kind": "file",
             "clean": True, "issues": []},
            {"title": "Схема складов", "path": "data/plan/shema-skladov.md", "kind": "file",
             "clean": False,
             "issues": ["в файле есть ход обсуждения: «предложил агент» (строка 12)"]},
            {"title": "Папка плана", "path": "data/plan", "kind": "folder", "clean": None, "issues": []},
        ],
        "source": "lead",
    },
    "t_9f3c2a10": {
        "version": 1,
        "result_kind": "document",
        "headline": "Котировки у поставщиков собраны в один документ: четыре раздела, "
                    "цены и сроки на одной странице",
        "summary_md": "Собраны ответы пяти поставщиков упаковки: цена за единицу, срок "
                      "поставки, минимальная партия. Два поставщика дали скидку за объём. "
                      "Вопрос по сроку у третьего — уточняется.",
        "blocks": [
            {"id": "b1", "title": "Поставщики", "status": "done",
             "function": "Пять поставщиков, контакты и условия — одной таблицей", "links": []},
            {"id": "b2", "title": "Цены", "status": "done",
             "function": "Цена за единицу и скидка за объём, пересчёт на месяц", "links": []},
            {"id": "b3", "title": "Сроки", "status": "partial",
             "function": "Сроки поставки: четыре подтверждены, у одного уточняется", "links": []},
            {"id": "b4", "title": "Что дальше", "status": "open",
             "function": "Выбрать двух поставщиков и взять пробную партию", "links": []},
        ],
        "edges": [{"from": "b1", "to": "b2", "label": "условия"}, {"from": "b2", "to": "b3"},
                  {"from": "b3", "to": "b4"}],
        "decisions": [{"id": "d1", "text": "Сравниваем по цене за единицу с пересчётом на месяц"}],
        "key_files": [
            {"title": "Котировки", "path": "data/plan/kotirovki.md", "kind": "file",
             "clean": True, "issues": []},
        ],
        "source": "lead",
    },
}

#: Картины в памяти (правки мока).
_PICTURES: dict[str, dict] = {}
#: Обсуждение свода в памяти: {rid: [item, ...]} (K3).
_FEEDBACK: dict[str, list] = {}
#: Счётчик замечаний для устойчивых id.
_SEQ: dict[str, int] = {}

#: Замечания, которыми уже учтена версия свода (проверка «учтено в vN»).
FEEDBACK_SEEDS = {
    "t_a1b2c3d4": [
        {"id": "f1", "text": "Подпишите, чья смена открывает день: диспетчер или склад",
         "anchor": {"kind": "block", "id": "b2", "title": "Загрузка склада"},
         "svod_version": 2, "status": "answered", "answered_in": 3},
        {"id": "f2", "text": "Покажите, что делать с ночной сменой — это главный риск",
         "anchor": None, "svod_version": 3, "status": "sent", "answered_in": None},
    ],
}


def _now() -> int:
    """Отметка времени, секунды."""
    return int(time.time())


def picture_of(rid: str) -> dict:
    """Картина задачи в форме K2; ``present: false`` — старая задача."""
    key = str(rid or "")
    if key in _PICTURES:
        return _PICTURES[key]
    seed = SEEDS.get(key)
    if not seed:
        return {"present": False, "version": 0, "result_kind": "other",
                "labels": dict(LABELS["other"]), "headline": "", "summary_md": "",
                "blocks": [], "edges": [], "decisions": [], "key_files": [],
                "limits": dict(LIMITS), "source": "lead"}
    pic = copy.deepcopy(seed)
    pic["present"] = True
    pic["labels"] = dict(LABELS.get(str(pic.get("result_kind")), LABELS["other"]))
    pic["limits"] = dict(LIMITS)
    _PICTURES[key] = pic
    return pic


def feedback_of(rid: str) -> list:
    """Замечания человека к своду: свежие первыми, не больше 20 (K3)."""
    key = str(rid or "")
    if key not in _FEEDBACK:
        _FEEDBACK[key] = copy.deepcopy(FEEDBACK_SEEDS.get(key) or [])
    return _FEEDBACK[key]


def feedback_block(rid: str) -> dict:
    """Поле ``svod_feedback`` детали задачи: ``{open, items}``."""
    items = feedback_of(rid)
    recent = sorted(items, key=lambda it: int(it.get("at") or 0), reverse=True)[:20]
    opened = any(str(it.get("status")) == "sent" for it in items)
    return {"open": opened, "items": copy.deepcopy(recent)}


def _anchor(raw) -> dict | None:
    """Якорь замечания: только известные виды, пустой — None."""
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "").strip()
    if kind not in ("block", "paragraph", "decision", "file"):
        return None
    ident = str(raw.get("id") or "").strip()[:64]
    title = str(raw.get("title") or "").strip()[:200]
    if not ident and not title:
        return None
    return {"kind": kind, "id": ident, "title": title}


def send_feedback(rid: str, body: dict) -> dict:
    """Действие ``svod_feedback`` (K3): одно замечание в очередь руководителю."""
    text = str((body or {}).get("text") or "").strip()[:4000]
    files = [str(a) for a in ((body or {}).get("attachments") or []) if str(a).strip()][:30]
    if not text and not files:
        return {"ok": False, "bad": "Напишите замечание или приложите файл — пустое сообщение отправить нельзя"}
    intent = str((body or {}).get("intent") or "feedback").strip()
    if intent not in ("feedback", "build_picture"):
        intent = "feedback"
    key = str(rid or "")
    _SEQ[key] = int(_SEQ.get(key) or 0) + 1
    pic = picture_of(key)
    item = {
        "id": "f%d" % (100 + int(_SEQ[key])),
        "at": _now(),
        "text": text,
        "attachments": files,
        "anchor": _anchor((body or {}).get("anchor")),
        "svod_version": int(pic.get("version") or 0),
        "status": "sent",
        "answered_in": None,
        "intent": intent,
    }
    feedback_of(key).append(item)
    waiting = "ждёт руководителя"
    message = ("Замечание отправлено руководителю (%s). Ответ — новая версия свода."
               % waiting) if intent == "feedback" else \
              "Просьба собрать картину отправлена руководителю (%s)." % waiting
    return {"ok": True, "action": "svod_feedback", "feedback": copy.deepcopy(item),
            "svod_feedback": feedback_block(key), "message": message}


def request_picture(rid: str) -> dict:
    """Действие ``picture_request`` (K2): просьба собрать картину из готового."""
    key = str(rid or "")
    _SEQ[key] = int(_SEQ.get(key) or 0) + 1
    item = {
        "id": "f%d" % (100 + int(_SEQ[key])),
        "at": _now(),
        "text": "Собери картину из уже готовых файлов и результатов, работу не повторяй",
        "attachments": [],
        "anchor": None,
        "svod_version": int(picture_of(key).get("version") or 0),
        "status": "sent",
        "answered_in": None,
        "intent": "build_picture",
    }
    feedback_of(key).append(item)
    return {"ok": True, "action": "picture_request",
            "message": "Просьба собрать картину отправлена руководителю (ждёт руководителя).",
            "svod_feedback": feedback_block(key)}


def attach(app, detail: dict) -> dict:
    """Положить `picture` и `svod_feedback` в деталь задачи (K2/K3)."""
    if not isinstance(detail, dict):
        return detail
    rid = str(detail.get("id") or "")
    detail["picture"] = picture_of(rid)
    detail["svod_feedback"] = feedback_block(rid)
    return detail


def handle(app, method: str, path: str, query: dict, body: dict):
    """GET/POST-ветка мока; ``None`` — не наш маршрут."""
    path = str(path)
    if method == "GET":
        m = re.fullmatch(r"/api/requests/([A-Za-z0-9_.-]{1,64})/picture", path)
        if m:
            rid = m.group(1)
            return 200, {"picture": picture_of(rid), "root_id": rid, "at": _now()}
        return None
    if method != "POST":
        return None
    m = re.fullmatch(r"/api/requests/([A-Za-z0-9_.-]{1,64})/actions", path)
    if not m:
        return None
    action = str((body or {}).get("action") or "")
    if action not in ("svod_feedback", "picture_request"):
        return None
    rid = m.group(1)
    if action == "picture_request":
        return 200, request_picture(rid)
    res = send_feedback(rid, body or {})
    if not res.get("ok"):
        from mock_core import ApiError
        raise ApiError(400, "bad_request", res.get("bad") or "Замечание не отправлено", {})
    return 200, res
