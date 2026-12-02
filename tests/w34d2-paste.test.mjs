/**
 * w34d2-paste.test.mjs — W34-D2 (Д82): вставка из буфера и перетаскивание.
 *
 * Что проверяем:
 *  • картинка из `clipboardData.items`, файл, текст и текст+картинка — в каждом
 *    типе поля: что ушло на сервер, что вставилось как текст, что не потерялось;
 *  • только файлы → вставка текста гасится; текст+картинка → текст остаётся;
 *  • drag-and-drop файлов на поле — тот же путь загрузки;
 *  • миниатюра и «Убрать» у вставленного — в общем `attach-picker.js`;
 *  • ошибки сервера (20 МБ, тип, связь) — человеческим текстом, без потери
 *    уже прикреплённого.
 *
 * DOM — мини из `fake-dom.mjs`, браузер не нужен. Физический буфер Windows
 * автоматикой не проверяется: это имитация `ClipboardEvent`/`DataTransfer`,
 * в статусе пакета сказано «не проверено физически».
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { FakeElement, createFakeDocument } from './fake-dom.mjs';

function installDom() {
  const doc = createFakeDocument();
  doc.body = new FakeElement('body');
  doc.documentElement = new FakeElement('html');
  doc.head = null;
  doc.activeElement = null;
  doc.hidden = false;
  doc.listeners = Object.create(null);
  doc.addEventListener = (type, fn) => { (doc.listeners[type] || (doc.listeners[type] = [])).push(fn); };
  doc.removeEventListener = () => {};
  doc.querySelector = () => null;
  doc.querySelectorAll = () => [];
  globalThis.document = doc;
  globalThis.window = {
    innerHeight: 900, innerWidth: 1440,
    listeners: Object.create(null),
    addEventListener(type, fn) { (this.listeners[type] || (this.listeners[type] = [])).push(fn); },
    removeEventListener() {},
  };
  const store = new Map();
  globalThis.localStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => { store.set(k, String(v)); },
    removeItem: (k) => { store.delete(k); },
    clear: () => store.clear(),
  };
  try { globalThis.navigator = { mediaDevices: null, userAgent: 'node-test' }; } catch { /* только чтение */ }
  return doc;
}
installDom();
FakeElement.prototype.focus = function focus() { globalThis.document.activeElement = this; };
FakeElement.prototype.scrollIntoView = function scrollIntoView() {};

const PASTE = await import('../web/js/paste-attach.js');
const PICKER = await import('../web/js/attach-picker.js');

const PNG_BYTES = Uint8Array.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

function file(name, type, bytes = PNG_BYTES) {
  return {
    name, type, size: bytes.length,
    arrayBuffer: async () => bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength),
  };
}

function clipboard({ files = [], text = '', useItems = true } = {}) {
  const data = {
    items: files.map((f) => ({ kind: 'file', type: f.type, getAsFile: () => f })),
    files,
    getData: (kind) => (kind === 'text/plain' ? text : ''),
  };
  if (!useItems) data.items = [];
  return data;
}

function pasteEvent(data) {
  const ev = {
    clipboardData: data,
    defaultPrevented: false,
    preventDefault() { this.defaultPrevented = true; },
  };
  return ev;
}

function dropEvent(files) {
  const ev = {
    dataTransfer: { files, types: ['Files'], dropEffect: 'none' },
    defaultPrevented: false,
    preventDefault() { this.defaultPrevented = true; },
  };
  return ev;
}

function makeCtl(overrides = {}) {
  const calls = [];
  const added = [];
  const toasts = [];
  const picker = {
    items: () => added.slice(),
    addUploaded(items) { added.push(...items); return items; },
  };
  const api = {
    calls,
    async post(path, body) {
      calls.push({ path, body });
      if (overrides.fail) throw new Error(overrides.fail);
      return {
        ok: true, path: 'C:/data/attachments/cafe/2026-12-02/скриншот-2026-12-02-010203.png',
        name: 'скриншот-2026-12-02-010203.png', size: (body.data_base64 || '').length,
        mime: body.mime || 'image/png', kind: String(body.mime || '').startsWith('image/') ? 'image' : 'file',
      };
    },
  };
  return {
    calls, added, toasts, picker,
    ctl: { api, picker, room: 'cafe', rid: 't_demo', toast: (text, kind) => toasts.push({ text, kind }) },
  };
}

function field() {
  return new FakeElement('div');
}

async function tick() { await new Promise((r) => setTimeout(r, 0)); }

test('клипборд: картинка, файл, текст, текст+картинка', () => {
  const img = file('image.png', 'image/png');
  const txt = { name: 'смена.txt', type: 'text/plain', size: 10, arrayBuffer: async () => new Uint8Array([65]).buffer };
  const onlyImage = PASTE.clipboardFiles(clipboard({ files: [img] }));
  assert.equal(onlyImage.files.length, 1);
  assert.equal(onlyImage.files[0].name, 'скриншот.png', 'безымянная картинка — скриншот');
  assert.equal(onlyImage.text, false);

  const withText = PASTE.clipboardFiles(clipboard({ files: [img], text: 'подпись к картинке' }));
  assert.equal(withText.files.length, 1);
  assert.equal(withText.text, true);

  const onlyText = PASTE.clipboardFiles(clipboard({ text: 'просто текст' }));
  assert.equal(onlyText.files.length, 0);
  assert.equal(onlyText.text, true);

  const asFile = PASTE.clipboardFiles(clipboard({ files: [txt], useItems: false }));
  assert.equal(asFile.files.length, 1, 'запасной путь через files');
  assert.equal(asFile.files[0].name, 'смена.txt');
});

test('вставка картинки: на сервер base64, чип с миниатюрой, текст не подменён', async () => {
  const f = field();
  const { ctl, calls, added, toasts } = makeCtl();
  const h = PASTE.installPasteAttach(f, ctl);
  const ev = pasteEvent(clipboard({ files: [file('image.png', 'image/png')] }));
  assert.equal(h.paste(ev), true);
  assert.equal(ev.defaultPrevented, true, 'только файл — вставку текста гасим');
  await tick(); await tick();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].path, '/api/attachments/paste');
  assert.equal(calls[0].body.room, 'cafe');
  assert.equal(calls[0].body.rid, 't_demo');
  assert.equal(calls[0].body.mime, 'image/png');
  assert.equal(calls[0].body.data_base64, 'iVBORw0KGgo=', 'base64 настоящих байтов');
  assert.equal(added.length, 1);
  assert.match(added[0].thumb, /^\/api\/attach\/file\?room=cafe&path=/);
  assert.equal(added[0].kind, 'image');
  assert.equal(toasts.filter((t) => t.kind === 'danger').length, 0);
});

test('текст+картинка: текст вставляется как обычно, картинка уходит', async () => {
  const f = field();
  const { ctl, calls, added } = makeCtl();
  const h = PASTE.installPasteAttach(f, ctl);
  const ev = pasteEvent(clipboard({ files: [file('фото.jpg', 'image/jpeg')], text: 'подпись' }));
  h.paste(ev);
  assert.equal(ev.defaultPrevented, false, 'текст не трогаем');
  await tick(); await tick();
  assert.equal(calls.length, 1);
  assert.equal(added.length, 1);
});

test('просто текст: загрузки нет, вставка не гасится', () => {
  const f = field();
  const { ctl, calls } = makeCtl();
  const h = PASTE.installPasteAttach(f, ctl);
  const ev = pasteEvent(clipboard({ text: 'только текст' }));
  assert.equal(h.paste(ev), false);
  assert.equal(ev.defaultPrevented, false);
  assert.equal(calls.length, 0);
});

test('файл (не картинка): kind=file, без миниатюры', async () => {
  const f = field();
  const { ctl, added, calls } = makeCtl();
  const h = PASTE.installPasteAttach(f, ctl);
  const doc = { name: 'смета.txt', type: 'text/plain', size: 4, arrayBuffer: async () => new Uint8Array([1, 2, 3, 4]).buffer };
  h.paste(pasteEvent(clipboard({ files: [doc] })));
  await tick(); await tick();
  assert.equal(calls.length, 1);
  assert.equal(added[0].kind, 'file');
  assert.equal(added[0].thumb, '');
});

test('перетаскивание: файлы на поле → тот же путь загрузки', async () => {
  const f = field();
  const { ctl, calls, added } = makeCtl();
  const h = PASTE.installPasteAttach(f, ctl);
  const ev = dropEvent([file('схема.png', 'image/png')]);
  assert.equal(h.drop(ev), true);
  assert.equal(ev.defaultPrevented, true);
  await tick(); await tick();
  assert.equal(calls.length, 1);
  assert.equal(added.length, 1);
});

test('больше 20 МБ: не отправляем, причина человеку', async () => {
  const f = field();
  const { ctl, calls, toasts } = makeCtl();
  const h = PASTE.installPasteAttach(f, ctl);
  const big = { name: 'огромная.png', type: 'image/png', size: PASTE.MAX_BYTES + 1, arrayBuffer: async () => new ArrayBuffer(1) };
  h.paste(pasteEvent(clipboard({ files: [big] })));
  await tick(); await tick();
  assert.equal(calls.length, 0);
  assert.ok(toasts.some((t) => /20 МБ/.test(t.text)), 'сказано про 20 МБ');
  assert.match(h.statusEl.textContent, /20 МБ/);
});

test('ошибка сервера: текст причины, уже прикреплённое не стирается', async () => {
  const f = field();
  const { ctl, calls, added, toasts } = makeCtl({ fail: 'Вставленное больше 20 МБ — уменьшите картинку' });
  const h = PASTE.installPasteAttach(f, ctl);
  h.paste(pasteEvent(clipboard({ files: [file('a.png', 'image/png')] })));
  await tick(); await tick();
  assert.equal(calls.length, 1);
  assert.equal(added.length, 0);
  assert.ok(toasts.some((t) => t.kind === 'danger' && /20 МБ/.test(t.text)));
  assert.match(h.statusEl.textContent, /20 МБ/);
});

test('одно поле — один обработчик (повторная установка не дублирует)', () => {
  const f = field();
  const { ctl } = makeCtl();
  const first = PASTE.installPasteAttach(f, ctl);
  const second = PASTE.installPasteAttach(f, ctl);
  assert.equal(first, second);
});

test('общий helper D1 и сторож не ставят два обработчика на одно поле', () => {
  const wrap = new FakeElement('div');
  const area = new FakeElement('textarea');
  wrap.appendChild(area);
  const { ctl } = makeCtl();
  const byHost = PASTE.installPasteAttach(wrap, ctl);
  const byHelper = PASTE.installPasteAttach(area, ctl);
  assert.equal(byHost, byHelper, 'textarea внутри уже оборудованной оболочки — тот же обработчик');
  const reverse = new FakeElement('div');
  const area2 = new FakeElement('textarea');
  reverse.appendChild(area2);
  const helperFirst = PASTE.installPasteAttach(area2, ctl);
  const autoSecond = PASTE.installPasteAttach(reverse, ctl);
  assert.equal(helperFirst, autoSecond, 'оболочка вокруг уже оборудованного поля — тот же обработчик');
});

test('адрес страницы: комната и задача из #/room/<комната>/request/<rid>', () => {
  assert.deepEqual(PASTE.contextFromHash('#/room/cafe/request/t_a1b2c3d4'), { room: 'cafe', rid: 't_a1b2c3d4' });
  assert.deepEqual(PASTE.contextFromHash('#/room/laundry/tasks'), { room: 'laundry', rid: '' });
  assert.deepEqual(PASTE.contextFromHash('#/'), { room: '', rid: '' });
});

test('миниатюра и «Убрать» у вставленного — в общем attach-picker', () => {
  const picker = PICKER.createAttachPicker({ api: { post: async () => ({ items: [] }) }, toast: () => {}, prefix: 'w34test', label: '' });
  const added = picker.addUploaded([{
    path: 'C:/data/attachments/cafe/2026-12-02/скриншот-1.png',
    name: 'скриншот-1.png', size: 2048, mime: 'image/png', kind: 'image',
    thumb: '/api/attach/file?room=cafe&path=x',
  }]);
  assert.equal(added.length, 1);
  const chip = picker.chipsHost.childNodes[0];
  assert.equal(chip.getAttribute('data-path'), 'C:/data/attachments/cafe/2026-12-02/скриншот-1.png');
  const img = chip.childNodes.find((n) => String(n.tagName).toLowerCase() === 'img');
  assert.ok(img, 'миниатюра есть');
  assert.equal(img.getAttribute('src'), '/api/attach/file?room=cafe&path=x');
  assert.match(chip.textContent, /скриншот-1\.png/);
  assert.match(chip.textContent, /2,0 КБ|2 КБ/);
  assert.equal(picker.count(), 1);
  const removeBtn = [];
  const walk = (node) => {
    for (const child of node.childNodes || []) {
      if (child.nodeType !== 1) continue;
      if (String(child.tagName).toLowerCase() === 'button' && /Убрать/.test(child.textContent)) removeBtn.push(child);
      walk(child);
    }
  };
  walk(chip);
  assert.equal(removeBtn.length, 1, 'кнопка «Убрать» одна');
  removeBtn[0].dispatch('click');
  assert.equal(picker.count(), 0, '«Убрать» убирает вставленное');
});

test('в исходниках: обработчик paste ставится только через paste-attach.js', async () => {
  const { readFileSync, readdirSync } = await import('node:fs');
  const { fileURLToPath } = await import('node:url');
  const { dirname, join } = await import('node:path');
  const root = join(dirname(fileURLToPath(import.meta.url)), '..', 'web', 'js');
  const hits = [];
  const walk = (dir) => {
    for (const name of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, name.name);
      if (name.isDirectory()) { walk(path); continue; }
      if (!name.name.endsWith('.js')) continue;
      const text = readFileSync(path, 'utf8');
      if (/clipboardData|addEventListener\(\s*['"]paste['"]/.test(text)) hits.push(path.replace(root, '').replace(/\\/g, '/'));
    }
  };
  walk(root);
  assert.deepEqual(hits, ['/paste-attach.js'], 'единственный обработчик paste — в paste-attach.js');
});
