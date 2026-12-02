# -*- coding: utf-8 -*-
"""Карта задачи: граф из данных задачи, раскладка по слоям, кеш по отпечатку (W33-M).

Зачем
-----
Человек должен видеть задачу целиком — этапы, пункты плана, ветки, вопросы,
решения, файлы, карточки-дети и блоки картины результата — и связи между ними.
С волны 33 (дефекты 61–63, контракт K4) раскладку считает СЕРВЕР: клиент больше
не пересчитывает координаты при каждом показе и не тратит кадр на масштаб.

Правила
-------
* Источник — уже прочитанная деталь задачи (``engine_read.request_detail``):
  ``next_steps``, ``open_questions``, ``decisions``, ``artifacts``, ``tree``,
  ``plan`` (контракт волны 32) и необязательный ``picture`` (картина результата,
  контракт K2). Модели не вызываются, диск не читается.
* Есть ``picture.blocks`` — узлы берутся из картины (``kind: block``), связи — из
  ``picture.edges``; иначе карта строится из дерева задачи (``source: tree``).
* Раскладка: дерево — колонки по видам узлов; картина — слои по связям. Каждый
  узел получает ``x, y, w, h``, холст — ``canvas {w, h}``.
* Отпечаток ``fingerprint`` покрывает ВСЁ, что видно на карте, и не зависит от
  времени: одинаковые данные дают одинаковый отпечаток и одинаковый ETag, а
  значит 304 без перерисовки (дефект 63).
* Готовая раскладка кешируется по отпечатку (не больше 24 карт в памяти).
* Нет данных — карта из одного узла (сама задача) и ``empty: True``: клиент
  объясняет, что появится, а не показывает пустоту.
* Битые элементы данных не роняют карту: элемент без текста пропускается.
"""
from __future__ import annotations

import hashlib
import json
import math
import re

#: Виды узлов карты. Порядок = порядок колонок в раскладке дерева.
KINDS = ("task", "step", "plan_item", "branch", "question", "decision",
         "child", "file", "block")

#: Виды связей: родитель, зависимость, ответ, результат.
EDGE_KINDS = ("parent", "depends", "answer", "result")

MAX_TITLE = 160
MAX_SUMMARY = 300
MAX_FILES = 40
MAX_ITEMS = 400
MAX_BLOCKS = 24

#: Размер узла и шаг сетки (px до масштаба). Клиент масштабирует transform'ом.
NODE_W = 216
NODE_H = 58
GAP_X = 74
GAP_Y = 22

#: Кеш готовых карт по отпечатку данных (дефект 63: раскладку не считаем заново).
LAYOUT_CACHE_MAX = 24
_LAYOUT_CACHE: dict[str, dict] = {}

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

    def node(self, nid: str, kind: str, title, status, ref=None,
             summary="") -> str | None:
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
                           "ref": dict(ref or {}),
                           "summary": _text(summary, MAX_SUMMARY)})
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
        files.append((title or path, path,
                      entry.get("state") or ("ok" if entry.get("exists") else "missing")))

    for entry in items or []:
        take(entry)
    for index, (title, path, state) in enumerate(files[:limit]):
        nid = _file_id(path, index)
        note = "Файл задачи: %s" % path if path else "Файл задачи"
        if out.node(nid, "file", title, state, {"type": "file", "id": path or title},
                    summary=note):
            out.edge(task_id, nid, "parent")


def _plan_nodes(plan, out: _Graph, task_id: str, task_by_id: dict) -> None:
    """Пункты плана и ветки (контракт волны 32) — если пакет плана отдал данные."""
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
        note = "Пункт плана (%s)" % kind
        if item.get("needs_material"):
            note += "; нужен материал от вас"
        nid = out.node("plan:%s" % iid, "plan_item", item.get("text"), status, ref,
                       summary=note)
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
                       {"type": "branch", "id": str(bid)},
                       summary="Ветка плана: вариант хода работы")
        if not nid:
            continue
        out.edge(task_id, nid, "parent")
        task_ref = _text(branch.get("task_id"), 80)
        if task_ref and task_ref in task_by_id:
            # ветка стала отдельной карточкой — это результат решения по ветке
            out.edge(nid, task_by_id[task_ref], "result")


def _block_status(value) -> str:
    status = _text(value, 20).lower()
    return status if status in ("done", "partial", "open") else "unknown"


def _block_links(value) -> list:
    """Ссылки блока картины: только безопасные поля (файл, папка, другой блок)."""
    out = []
    for link in value if isinstance(value, list) else []:
        if not isinstance(link, dict):
            continue
        kind = _text(link.get("kind"), 10).lower()
        kind = kind if kind in ("file", "folder", "block") else "file"
        item = {"kind": kind, "title": _text(link.get("title"), 120)}
        target = _text(link.get("path") or link.get("ref"), 400)
        if target:
            item["path" if kind in ("file", "folder") else "ref"] = target
        if item["title"] or target:
            out.append(item)
    return out


def _picture_graph(picture: dict, out: _Graph) -> None:
    """Узлы блоков картины (K2): id узла = id блока — это и есть якорь замечания."""
    blocks = picture.get("blocks") if isinstance(picture.get("blocks"), list) else []
    raw_to_node = {}
    for index, block in enumerate(blocks[:MAX_BLOCKS]):
        if not isinstance(block, dict):
            continue
        raw = str(block.get("id") or "b%d" % (index + 1))
        nid = out.node(raw, "block", block.get("title"), _block_status(block.get("status")),
                       {"type": "block", "id": raw,
                        "links": _block_links(block.get("links"))},
                       summary=block.get("function"))
        if nid:
            raw_to_node[raw] = nid
    for edge in picture.get("edges") if isinstance(picture.get("edges"), list) else []:
        if not isinstance(edge, dict):
            continue
        src = raw_to_node.get(str(edge.get("from") or ""))
        dst = raw_to_node.get(str(edge.get("to") or ""))
        if src and dst:
            out.edge(src, dst, "parent")


# --- раскладка -------------------------------------------------------------

def _layout_columns(nodes: list) -> dict:
    """Дерево: колонки по видам, каждая центрируется по самой высокой."""
    columns = []
    for kind in KINDS:
        chunk = [n for n in nodes if n["kind"] == kind]
        if chunk:
            columns.append(chunk)
    known = set(KINDS)
    strangers = [n for n in nodes if n["kind"] not in known]
    if strangers:
        columns.append(strangers)

    heights = [len(col) * (NODE_H + GAP_Y) - GAP_Y for col in columns]
    tallest = max(heights) if heights else 0
    pos = {}
    for col_index, col in enumerate(columns):
        offset = (tallest - heights[col_index]) / 2
        x = col_index * (NODE_W + GAP_X)
        for row, node in enumerate(col):
            pos[node["id"]] = (x, offset + row * (NODE_H + GAP_Y))
    width = len(columns) * NODE_W + max(0, len(columns) - 1) * GAP_X if columns else NODE_W
    return {"pos": pos, "w": width, "h": tallest or NODE_H}


def _layout_layers(nodes: list, edges: list) -> dict:
    """Картина: слои по связям — корни слева, потомки правее."""
    ids = [n["id"] for n in nodes]
    known = set(ids)
    incoming = {nid: 0 for nid in ids}
    adjacency = {nid: [] for nid in ids}
    for edge in edges:
        src, dst = edge.get("from"), edge.get("to")
        if src in known and dst in known and src != dst:
            adjacency[src].append(dst)
            incoming[dst] += 1

    if not edges:
        # Связей нет — не выстраиваем бесконечную колонку: сетка, близкая к квадрату.
        count = len(ids)
        ncols = max(1, math.ceil(math.sqrt(count))) if count else 1
        per = max(1, math.ceil(count / ncols)) if count else 1
        layers = [{"idx": i // per, "ids": ids[i:i + per]}
                  for i in range(0, count, per)]
    else:
        layer_of = {}
        queue = [nid for nid in ids if incoming[nid] == 0]
        for nid in queue:
            layer_of[nid] = 0
        head = 0
        while head < len(queue):
            nid = queue[head]
            head += 1
            for child in adjacency[nid]:
                layer_of[child] = max(layer_of.get(child, 0), layer_of[nid] + 1)
                incoming[child] -= 1
                if incoming[child] == 0:
                    queue.append(child)
        # Цикл: оставшиеся узлы — в последний слой, схема не теряет их.
        fallback = max(layer_of.values(), default=-1) + 1
        for nid in ids:
            layer_of.setdefault(nid, fallback)
        spread = {}
        for nid in ids:
            spread.setdefault(layer_of[nid], []).append(nid)
        layers = [{"idx": idx, "ids": spread[idx]} for idx in sorted(spread)]

    heights = [len(layer["ids"]) * (NODE_H + GAP_Y) - GAP_Y for layer in layers]
    tallest = max(heights) if heights else 0
    pos = {}
    for layer in layers:
        offset = (tallest - heights[layer["idx"]]) / 2
        x = layer["idx"] * (NODE_W + GAP_X)
        for row, nid in enumerate(layer["ids"]):
            pos[nid] = (x, offset + row * (NODE_H + GAP_Y))
    width = len(layers) * NODE_W + max(0, len(layers) - 1) * GAP_X if layers else NODE_W
    return {"pos": pos, "w": width, "h": tallest or NODE_H}


def _fingerprint(source: str, nodes: list, edges: list, canvas: dict) -> str:
    """Отпечаток видимого: одинаковые данные → одинаковый ETag → 304."""
    data = {
        "source": source,
        "nodes": [[n["id"], n["kind"], n["title"], n["status"], n.get("summary", ""),
                   n.get("x"), n.get("y"), n.get("w"), n.get("h")] for n in nodes],
        "edges": [[e["from"], e["to"], e["kind"]] for e in edges],
        "canvas": [canvas.get("w"), canvas.get("h")],
    }
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _copy(payload: dict) -> dict:
    """Копия из кеша: вызывающий не должен портить общий объект."""
    return json.loads(json.dumps(payload, ensure_ascii=False))


def cache_size() -> int:
    """Сколько карт сейчас в кеше раскладки (для тестов и диагностики)."""
    return len(_LAYOUT_CACHE)


def clear_cache() -> None:
    """Сбросить кеш раскладки (тесты, перезагрузка данных)."""
    _LAYOUT_CACHE.clear()


def build_map(detail, *, rid=None, plan=None, picture=None,
              file_limit: int = MAX_FILES) -> dict:
    """Карта задачи из детали (``RequestDetail``). Ничего не пишет и не вызывает.

    :param detail: деталь задачи; пустая/битая деталь даёт карту из одной задачи
    :param rid: id задачи, если в детали его нет
    :param plan: план задачи (``detail.plan`` или ответ ``GET …/plan``)
    :param picture: картина результата (``detail.picture``, контракт K2)
    :param file_limit: потолок файлов на карте (схема не должна пухнуть)
    """
    data = detail if isinstance(detail, dict) else {}
    picture = picture if isinstance(picture, dict) else data.get("picture")
    root = _text(data.get("id") or rid, 80)
    title = _text(data.get("title_short") or data.get("title") or "Задача", 120) or "Задача"
    graph = _Graph()

    source = "tree"
    if isinstance(picture, dict) and isinstance(picture.get("blocks"), list) \
            and picture.get("blocks"):
        source = "picture"
        _picture_graph(picture, graph)
        if not graph.nodes:
            source = "tree"

    if source == "tree":
        task_id = graph.node("task:%s" % (root or "noid"), "task", title,
                             data.get("status") or "unknown",
                             {"type": "request", "id": root},
                             summary="Сама задача: %s" % title)

        # --- этапы (шаги) --------------------------------------------------
        for index, item in enumerate(data.get("next_steps") or [], 1):
            if isinstance(item, str):
                item = {"text": item}
            if not isinstance(item, dict):
                continue
            sid = item.get("id") or "ns_%d" % index
            note = "Этап работы"
            if item.get("owner"):
                note += "; исполнитель: %s" % _text(item.get("owner"), 80)
            nid = graph.node("step:%s" % sid, "step", item.get("text"),
                             _step_status(item), {"type": "step", "id": str(sid)},
                             summary=note)
            if nid:
                graph.edge(task_id, nid, "parent")

        # --- план и ветки (контракт B1; нет пакета — ключа просто не будет) --
        children = [c for c in (data.get("tree") or [])
                    if isinstance(c, dict) and c.get("id") and str(c.get("id")) != root]
        task_by_id = {str(c["id"]): "child:%s" % str(c["id"]) for c in children}
        _plan_nodes(plan if plan is not None else data.get("plan"), graph, task_id,
                    task_by_id)

        # --- вопросы -------------------------------------------------------
        for index, item in enumerate(data.get("open_questions") or [], 1):
            if isinstance(item, str):
                item = {"text": item}
            if not isinstance(item, dict):
                continue
            qid = item.get("id") or "q_%d" % index
            status = _question_status(item)
            nid = graph.node("question:%s" % qid, "question", item.get("text"),
                             status, {"type": "question", "id": str(qid)},
                             summary="Вопрос по задаче")
            if nid:
                graph.edge(task_id, nid, "parent")
                if status == "answered":
                    graph.edge(nid, task_id, "answer")

        # --- решения -------------------------------------------------------
        for index, item in enumerate(data.get("decisions") or [], 1):
            if isinstance(item, str):
                item = {"text": item}
            if not isinstance(item, dict):
                continue
            did = item.get("id") or "d_%d" % index
            nid = graph.node("decision:%s" % did, "decision", item.get("text"),
                             _decision_status(item), {"type": "decision", "id": str(did)},
                             summary="Решение по задаче")
            if nid:
                graph.edge(task_id, nid, "parent")

        # --- карточки-дети и зависимости между ними ------------------------
        for child in children:
            cid = str(child["id"])
            nid = graph.node("child:%s" % cid, "child", child.get("title") or cid,
                             child.get("status") or "unknown",
                             {"type": "card", "id": cid,
                              "role": child.get("role") or "worker"},
                             summary="Карточка исполнителя")
            if nid:
                graph.edge(task_id, nid, "parent")
        for child in children:
            cid = str(child["id"])
            for parent in child.get("parent_ids") or []:
                parent_id = task_by_id.get(str(parent))
                if parent_id and parent_id != "child:%s" % cid:
                    # карточка сделана из другой карточки — она от неё зависит
                    graph.edge(parent_id, "child:%s" % cid, "depends")

        # --- файлы ---------------------------------------------------------
        try:
            limit = max(0, min(int(file_limit or MAX_FILES), MAX_FILES))
        except (TypeError, ValueError):
            limit = MAX_FILES
        _artifacts(data.get("artifacts") or [], graph, task_id, limit)

    layout = (_layout_layers(graph.nodes, graph.edges) if source == "picture"
              else _layout_columns(graph.nodes))
    canvas = {"w": int(round(layout["w"])), "h": int(round(layout["h"]))}
    for node in graph.nodes:
        x, y = layout["pos"].get(node["id"], (0, 0))
        node["x"] = int(round(x))
        node["y"] = int(round(y))
        node["w"] = NODE_W
        node["h"] = NODE_H

    fingerprint = _fingerprint(source, graph.nodes, graph.edges, canvas)
    cached = _LAYOUT_CACHE.get(fingerprint)
    if cached is not None:
        return _copy(cached)

    counts = {kind: 0 for kind in KINDS}
    for node in graph.nodes:
        counts[node["kind"]] = counts.get(node["kind"], 0) + 1
    payload = {
        "nodes": graph.nodes,
        "edges": graph.edges,
        "canvas": canvas,
        "fingerprint": fingerprint,
        "source": source,
        "task": root,
        "counts": counts,
        "total": len(graph.nodes),
        "empty": not graph.nodes or (source == "tree" and len(graph.nodes) <= 1),
    }
    _cache_put(fingerprint, payload)
    return _copy(payload)


def _cache_put(key: str, payload: dict) -> None:
    _LAYOUT_CACHE.pop(key, None)
    _LAYOUT_CACHE[key] = payload
    while len(_LAYOUT_CACHE) > LAYOUT_CACHE_MAX:
        _LAYOUT_CACHE.pop(next(iter(_LAYOUT_CACHE)))
