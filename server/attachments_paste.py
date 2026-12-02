"""Вставка из буфера и перетаскивание: приём файла на сервере (W34-D2, Д82).

K4: ``POST /api/attachments/paste`` тело ``{room, rid, name, mime, data_base64}``
→ ``{ok, path, name, size, mime, kind: "image"|"file"}``.

Правила
-------
* Тело — base64 (браузер отдаёт так содержимое буфера). Допускается префикс
  data-URL. Предел — 20 МБ самих байтов; больше — 413 человеческим текстом.
* Тип проверяется по первым байтам, а не только по слову браузера: картинкой
  считается только настоящая картинка (PNG/JPEG/GIF/WebP/BMP), иначе — файл.
* Имя: у картинки без имени — ``скриншот-ГГГГ-ММ-ДД-ЧЧММСС.ext``; у файла —
  исходное имя, очищенное от путей и запрещённых символов.
* Запись — ТОЛЬКО в каталог данных приложения:
  ``<data>/attachments/<room>/<ГГГГ-ММ-ДД>/``. Ничего не перезаписываем: при
  совпадении имени добавляется ``-2``, ``-3``…
* Опасные для браузера и запускаемые типы (html, svg, js, exe, bat, ps1…)
  не принимаются: причина называется, файл не теряется молча.
* Файл, похожий на секрет, не принимается вставкой (скрепка умеет спросить
  подтверждение); причина называется.

Публично: ``MAX_BYTES``, ``PasteError``, ``save()``, ``sniff_mime()``,
``safe_name()``.
"""
from __future__ import annotations

import base64
import binascii
import os
import re
import time
from pathlib import Path

try:  # пакетный и «плоский» импорт
    from .attachments import is_secret
except ImportError:  # pragma: no cover
    from attachments import is_secret  # type: ignore

#: Предел содержимого вставки — 20 МБ (сами байты, не base64).
MAX_BYTES = 20 * 1024 * 1024

#: Каталог внутри данных приложения.
SUBDIR = "attachments"

#: Типы, которые браузер исполняет или система запускает: вставкой не принимаем.
BLOCKED_EXTS = frozenset({
    ".html", ".htm", ".xhtml", ".svg", ".js", ".mjs", ".vbs", ".scr",
    ".exe", ".bat", ".cmd", ".ps1", ".msi", ".com", ".dll", ".jar", ".lnk",
    ".reg", ".hta", ".wsf", ".cpl",
})

#: Что считаем картинкой по первым байтам.
IMAGE_TYPES = (
    ("image/png", b"\x89PNG\r\n\x1a\n", ".png"),
    ("image/jpeg", b"\xff\xd8\xff", ".jpg"),
    ("image/gif", b"GIF87a", ".gif"),
    ("image/gif", b"GIF89a", ".gif"),
    ("image/bmp", b"BM", ".bmp"),
)

IMAGE_LABEL = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif",
               "image/bmp": "bmp", "image/webp": "webp"}

_BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_ROOM_OK = re.compile(r"^[\w.-]{1,64}$", re.UNICODE)


class PasteError(Exception):
    """Вставка не принята: код, русский текст и HTTP-подсказка."""

    def __init__(self, code: str, message: str, *, status: int = 400, detail: dict | None = None):
        super().__init__(message)
        self.code = str(code or "paste_error")
        self.message = str(message)
        self.status = int(status)
        self.detail = dict(detail or {})
        self.detail.setdefault("reason", self.code)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message}


def sniff_mime(data: bytes) -> str:
    """MIME по первым байтам; пустая строка — не опознали."""
    head = bytes(data[:16])
    for mime, magic, _ext in IMAGE_TYPES:
        if head.startswith(magic):
            return mime
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):
        return "application/zip"
    return ""


def safe_name(raw: str, *, fallback_ext: str = "", image: bool = False,
              stamp: float | None = None) -> str:
    """Имя файла без путей и запрещённых символов; у картинки — «скриншот-…»."""
    now = time.localtime(stamp if stamp is not None else time.time())
    day = time.strftime("%Y-%m-%d", now)
    base = ""
    text = str(raw or "").strip()
    if text:
        base = _BAD_NAME.sub("", text.replace("/", " ").replace("\\", " ")).strip(" .")
        base = re.sub(r"\s+", " ", base)
    if image or not base or base.lower() in ("image.png", "image.jpg", "blob", "paste"):
        base = "скриншот-%s-%s%s" % (day, time.strftime("%H%M%S", now), fallback_ext or ".png")
    if len(base) > 120:
        stem, ext = os.path.splitext(base)
        base = stem[: max(1, 120 - len(ext))] + ext
    return base or "файл-" + time.strftime("%H%M%S", now)


def _decode(data_base64) -> bytes:
    raw = str(data_base64 or "").strip()
    if raw.lower().startswith("data:"):
        comma = raw.find(",")
        if comma < 0:
            raise PasteError("bad_data", "Вставленные данные не читаются — попробуйте вставить ещё раз.")
        raw = raw[comma + 1:]
    raw = re.sub(r"\s+", "", raw)
    if not raw:
        raise PasteError("empty", "Вставка пустая — в буфере нет файла или картинки.")
    try:
        return base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise PasteError("bad_base64", "Вставленные данные повреждены — скопируйте файл и вставьте ещё раз.") from None


def _create(folder: Path, name: str):
    """Создать файл с уникальным именем атомарно (O_EXCL) и вернуть (путь, дескриптор).

    Две одновременные вставки с одним именем не перезаписывают друг друга: одна
    берёт «скриншот-…png», вторая — «скриншот-…-2.png».
    """
    stem, ext = os.path.splitext(name)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    for n in range(1, 1000):
        candidate = folder / (name if n == 1 else "%s-%d%s" % (stem, n, ext))
        try:
            return candidate, os.open(candidate, flags, 0o666)
        except FileExistsError:
            continue
    raise PasteError("name_taken", "В папке вставок слишком много файлов с таким именем — "
                                   "переименуйте файл и повторите.", status=409)


def save(data_dir, room, data_base64, *, name: str = "", mime: str = "",
         rid: str = "", now: float | None = None) -> dict:
    """Сохранить вставленное в каталог данных и вернуть сведения (K4)."""
    room_id = str(room or "").strip()
    if not room_id:
        raise PasteError("room_required", "Не указана комната — вставка не сохранена.")
    if not _ROOM_OK.match(room_id) or room_id in (".", ".."):
        raise PasteError("bad_room", "Название комнаты не подходит для папки вставок.")
    data = _decode(data_base64)
    size = len(data)
    if size == 0:
        raise PasteError("empty", "Вставка пустая — в буфере нет файла или картинки.")
    if size > MAX_BYTES:
        raise PasteError(
            "too_big",
            "Вставленное больше 20 МБ — уменьшите картинку или прикрепите файл скрепкой.",
            status=413, detail={"size": size, "limit": MAX_BYTES})
    sniffed = sniff_mime(data)
    declared = str(mime or "").split(";")[0].strip().lower()
    image = sniffed.startswith("image/")
    kind = "image" if image else "file"
    final_mime = sniffed or declared or "application/octet-stream"
    if image and declared and not declared.startswith("image/"):
        raise PasteError("type_mismatch",
                         "Содержимое не совпадает с типом «%s» — вставка не сохранена." % declared)
    ext = ""
    for known, _magic, known_ext in IMAGE_TYPES:
        if known == sniffed:
            ext = known_ext
            break
    if sniffed == "image/webp":
        ext = ".webp"
    file_name = safe_name(name, fallback_ext=ext, image=image, stamp=now)
    suffix = Path(file_name).suffix.lower()
    if suffix in BLOCKED_EXTS:
        raise PasteError(
            "blocked_type",
            "Файлы «%s» не принимаются вставкой — они запускаются или исполняются в браузере. "
            "Сохраните файл и прикрепите его скрепкой, если он правда нужен." % suffix,
            status=415)
    if not image and is_secret(file_name):
        raise PasteError(
            "secret",
            "«%s» похож на секрет — вставкой такие файлы не принимаются. "
            "Если он правда нужен команде, прикрепите его скрепкой и подтвердите." % file_name,
            status=409)
    original = Path(str(name or "").replace("\\", "/")).name
    if not image and original and is_secret(original) and original != file_name:
        raise PasteError(
            "secret",
            "«%s» похож на секрет — вставкой такие файлы не принимаются. "
            "Если он правда нужен команде, прикрепите его скрепкой и подтвердите." % original,
            status=409)
    root = Path(data_dir).resolve() / SUBDIR
    day = time.strftime("%Y-%m-%d", time.localtime(now if now is not None else time.time()))
    folder = root / room_id / day
    try:
        folder.mkdir(parents=True, exist_ok=True)
        resolved = folder.resolve()
    except OSError as exc:
        raise PasteError("no_folder", "Не удалось создать папку вставок (%s)." % str(exc)[:120],
                         status=500) from exc
    if root.resolve() not in (resolved, *resolved.parents):
        raise PasteError("bad_path", "Папка вставок оказалась вне данных приложения — запись отменена.",
                         status=500)
    target, fd = _create(folder, file_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise PasteError("write_failed", "Не удалось сохранить вставленное (%s). Повторите." % str(exc)[:120],
                         status=500) from exc
    return {
        "ok": True,
        "path": str(target),
        "name": target.name,
        "size": size,
        "mime": final_mime,
        "kind": kind,
        "room": room_id,
        "rid": str(rid or "")[:80],
    }


__all__ = ["BLOCKED_EXTS", "IMAGE_TYPES", "MAX_BYTES", "PasteError", "SUBDIR",
           "safe_name", "save", "sniff_mime"]
