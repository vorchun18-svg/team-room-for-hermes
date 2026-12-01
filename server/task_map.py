# -*- coding: utf-8 -*-
"""Карта задачи (W32-D, дефект 39): граф из данных задачи, без вызовов моделей.

Зачем
-----
Человек должен видеть задачу целиком — этапы, пункты плана, ветки, вопросы,
решения, файлы и карточки-дети — и связи между ними. Схема-карта до сих пор
строилась только для КОМНАТЫ (``server/plan.py``, вкладка «Карта проекта»), а у
самой задачи её не было: оставался пустой отчёт.

Правила
-------
* Источник — уже прочитанная деталь задачи (``engine_read.request_detail``):
  ``next_steps``, ``open_questions``, ``decisions``, ``artifacts``, ``tree`` и,
  если пакет плана готов, ``plan`` (контракт волны 32: пункты и ветки).
* Модели не вызываются, диск не читается: чистая функция ``build_map``.
* Форма ответа — контракт ``GET /api/requests/<rid>/map``:
  ``{nodes: [{id, kind, title, status, ref}], edges: [{from, to, kind}]}``.
  Поля ``counts``/``generated_at`` добавлены сверху (клиенту нужны счётчики для
  заголовка блока); контрактные ключи не меняются.
* Нет данных — карта из одного узла (сама задача) и ``empty: True``: клиент
  объясняет, что появится, а не показывает пустоту.
* Битые элементы данных не роняют карту: элемент без текста пропускается.
"""
from __future__ import annotations

import hashlib
import re
import time

#: Виды узлов карты (контракт волны 32). Порядок = порядок колонок на схеме.
KINDS = ("task", "step", "plan_item", "branch", "question", "decision", "child", "file")

#: Виды связей: родитель, зависимость, ответ, результат.
EDGE_KINDS = ("parent", "depends", "answer", "result")

MAX_TITLE = 160
MAX_FILES = 40
MAX_ITEMS = 400

_SPACES = re.compile(r"\s+")


def _text(value, limit: int = MAX_TITLE) -> str:
    """Однострочный текст узла: без переносов, обрезанный по пределу."""
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        return ""
    text = _SPACES.sub(" ", value).strip()
    if len(text) > limit:
        text = text[: max(0, limit - 1)].rstrip() + "…"
    return text


def _ident(value) -> str:
    """Идентификатор узла: только безопасные знаки (в SVG id попадает как есть)."""
    raw = "" if value is None else str(value)
    safe = re.sub(r"[^A-Za-z0-9_.:-]", "-", raw).strip("-")
    safe = re.sub(r"\.{2,}", ".", safe).strip(".")
    return safe or "x"


def _file_id(path: str, index: int) -> str:
    """Стабильный id файла: путь не повторяем в id (он бывает длинным)."""
    digest = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:8]
    return "file:%s" % digest if path else "file:%d" % index


class _Graph:
    """Сборщик узлов и связей: дубли по id отбрасываются, порядок сохраняется."""

    def __init__(self):
        self.nodes = []
        self.edges = []
        self._node_ids = set()
        self._edge_keys = set()

    def node(self, nid: str, kind: str, title, status, ref=None) -> str | None:
        if len(self.nodes) >= MAX_ITEMS:
            return None
        text = _text(title)
        if not text:
            return None
        nid = _ident(nid)
        if nid in self._node_ids:
            return nid
        self._node_ids.add(nid)
        self.nodes.append({"id": nid, "kind": kind, "title": text,
                           "status": _text(status, 40) or "unknown",
                           "ref": dict(ref or {})})
        return nid

    def edge(self, src, dst, kind: str) -> None:
        if not src or not dst or src == dst:
            return
        if kind not in EDGE_KINDS:
            kind = "parent"
        key = (src, dst, kind)
        if key in self._edge_keys:
            return
        self._edge_keys.add(key)
        self.edges.append({"from": src, "to": dst, "kind": kind})


def _step_status(item: dict) -> str:
    state = _text(item.get("state"), 20).lower() or "open"
    if item.get("cancelled_by_answer") or item.get("cancelled_reason"):
        return "cancelled"
    return state


def _question_status(item: dict) -> str:
    if item.get("answered") or _text(item.get("answer")):
        return "answered"
    if item.get("dismissed"):
        return "dismissed"
    if item.get("blocking"):
        return "blocking"
    return _text(item.get("state"), 20).lower() or "waiting"


def _decision_status(item: dict) -> str:
    status = _text(item.get("status"), 20).lower()
    return status if status in ("proposed", "accepted", "rejected", "discuss",
                                "dismissed", "superseded") else "proposed"


def _artifacts(items, out: _Graph, task_id: str, limit: int = MAX_FILES) -> None:
    """Файлы задачи: папки раскрываем на один уровень, потолок — ``limit``."""
    files = []

    def take(entry, folder_title=""):
        if not isinstance(entry, dict):
            return
        if entry.get("kind") == "folder" and isinstance(entry.get("items"), list):
            for child in entry["items"]:
                take(child, _text(entry.get("title"), 60) or folder_title)
            return
        path = _text(entry.get("path"), 400)
        title = _text(entry.get("title"), 120) or path.rsplit("/", 1)[-1]
        if not title and not path:
            return
        files.append((title or path, path, entry.get("state") or ("ok" if entry.get("exists") else "missing")))

    for entry in items or []:
        take(entry)
    for index, (title, path, state) in enumerate(files[:limit]):
        nid = _file_id(path, index)
        if out.node(nid, "file", title, state, {"type": "file", "id": path or title}):
            out.edge(task_id, nid, "parent")


def _plan_nodes(plan, out: _Graph, task_id: str, task_by_id: dict) -> None:
    """Пункты плана и ветки (контракт волны 32) — только если пакет плана отдал данные."""
    if not isinstance(plan, dict):
        return
    items = plan.get("items") if isinstance(plan.get("items"), list) else []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        iid = item.get("id") or "p%d" % (index + 1)
        kind = _text(item.get("kind"), 20).lower()
        kind = kind if kind in ("step", "question", "decision", "risk") else "step"
        status = _text(item.get("status"), 20).lower() or "proposed"
        if status not in ("proposed", "agreed", "disputed", "rejected"):
            status = "proposed"
        ref = {"type": "plan_item", "id": str(iid), "item_kind": kind}
        if item.get("needs_material"):
            ref["needs_material"] = True
        nid = out.node("plan:%s" % iid, "plan_item", item.get("text"), status, ref)
        if nid:
            out.edge(task_id, nid, "parent")

    branches = plan.get("branches") if isinstance(plan.get("branches"), list) else []
    for index, branch in enumerate(branches):
        if not isinstance(branch, dict):
            continue
        bid = branch.get("id") or "b%d" % (index + 1)
        title = branch.get("title") or branch.get("custom_text") or "Ветка"
        status = _text(branch.get("status"), 20).lower() or "proposed"
        nid = out.node("branch:%s" % bid, "branch", title, status,
                       {"type": "branch", "id": str(bid)})
        if not nid:
            continue
        out.edge(task_id, nid, "parent")
        task_ref = _text(branch.get("task_id"), 80)
        if task_ref and task_ref in task_by_id:
            # ветка стала отдельной карточкой — это результат решения по ветке
            out.edge(nid, task_by_id[task_ref], "result")


def build_map(detail, *, rid=None, plan=None, file_limit: int = MAX_FILES) -> dict:
    """Карта задачи из детали (``RequestDetail``). Ничего не пишет и не вызывает.

    :param detail: деталь задачи; пустая/битая деталь даёт карту из одной задачи
    :param rid: id задачи, если в детали его нет
    :param plan: план задачи (``detail.plan`` или ответ ``GET …/plan``)
    :param file_limit: потолок файлов на карте (схема не должна пухнуть)
    """
    data = detail if isinstance(detail, dict) else {}
    root = _text(data.get("id") or rid, 80)
    graph = _Graph()
    title = _text(data.get("title_short") or data.get("title") or "Задача", 120) or "Задача"
    task_id = graph.node("task:%s" % (root or "noid"), "task", title,
                         data.get("status") or "unknown", {"type": "request", "id": root})

    # --- этапы (шаги) ------------------------------------------------------
    for index, item in enumerate(data.get("next_steps") or [], 1):
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, dict):
            continue
        sid = item.get("id") or "ns_%d" % index
        nid = graph.node("step:%s" % sid, "step", item.get("text"), _step_status(item),
                         {"type": "step", "id": str(sid)})
        if nid:
            graph.edge(task_id, nid, "parent")

    # --- план и ветки (контракт B1; пока пакета нет — ключа просто не будет) --
    children = [c for c in (data.get("tree") or [])
                if isinstance(c, dict) and c.get("id") and str(c.get("id")) != root]
    task_by_id = {str(c["id"]): "child:%s" % str(c["id"]) for c in children}
    _plan_nodes(plan if plan is not None else data.get("plan"), graph, task_id, task_by_id)

    # --- вопросы -----------------------------------------------------------
    for index, item in enumerate(data.get("open_questions") or [], 1):
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, dict):
            continue
        qid = item.get("id") or "q_%d" % index
        status = _question_status(item)
        nid = graph.node("question:%s" % qid, "question", item.get("text"), status,
                         {"type": "question", "id": str(qid)})
        if nid:
            graph.edge(task_id, nid, "parent")
            if status == "answered":
                graph.edge(nid, task_id, "answer")

    # --- решения -----------------------------------------------------------
    for index, item in enumerate(data.get("decisions") or [], 1):
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, dict):
            continue
        did = item.get("id") or "d_%d" % index
        nid = graph.node("decision:%s" % did, "decision", item.get("text"), _decision_status(item),
                         {"type": "decision", "id": str(did)})
        if nid:
            graph.edge(task_id, nid, "parent")

    # --- карточки-дети и зависимости между ними ----------------------------
    for child in children:
        cid = str(child["id"])
        nid = graph.node("child:%s" % cid, "child", child.get("title") or cid,
                         child.get("status") or "unknown",
                         {"type": "card", "id": cid, "role": child.get("role") or "worker"})
        if nid:
            graph.edge(task_id, nid, "parent")
    for child in children:
        cid = str(child["id"])
        for parent in child.get("parent_ids") or []:
            parent_id = task_by_id.get(str(parent))
            if parent_id and parent_id != "child:%s" % cid:
                # карточка сделана из другой карточки — она от неё зависит
                graph.edge(parent_id, "child:%s" % cid, "depends")

    # --- файлы -------------------------------------------------------------
    try:
        limit = max(0, min(int(file_limit or MAX_FILES), MAX_FILES))
    except (TypeError, ValueError):
        limit = MAX_FILES
    _artifacts(data.get("artifacts") or [], graph, task_id, limit)

    counts = {kind: 0 for kind in KINDS}
    for node in graph.nodes:
        counts[node["kind"]] = counts.get(node["kind"], 0) + 1
    return {
        "nodes": graph.nodes,
        "edges": graph.edges,
        "task": root,
        "counts": counts,
        "total": len(graph.nodes),
        "empty": len(graph.nodes) <= 1,
        "generated_at": int(time.time()),
    }
