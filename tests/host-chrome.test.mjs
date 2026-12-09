/**
 * host-chrome.test.mjs — отступ под кнопки окна Hermes 1.0.0 (свернуть/развернуть/закрыть).
 *
 *   node --test tests/host-chrome.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { applyHostChrome } from '../web/js/theme-bridge.js';

function fakeRoot() {
  const vars = {};
  return {
    vars,
    dataset: {},
    style: { setProperty: (name, value) => { vars[name] = value; } }
  };
}

test('кнопки окна перекрывают комнату: задаются отступ справа и высота шапки', () => {
  const root = fakeRoot();
  assert.equal(applyHostChrome({ chrome: { end: 144, top: 34 } }, root), true);
  assert.equal(root.vars['--host-controls-end'], '144px');
  assert.equal(root.vars['--host-controls-top'], '34px');
  assert.equal(root.dataset.hostChrome, '1');
});

test('перекрытия нет (0/0): отметка снимается', () => {
  const root = fakeRoot();
  applyHostChrome({ chrome: { end: 144, top: 34 } }, root);
  assert.equal(applyHostChrome({ chrome: { end: 0, top: 0 } }, root), true);
  assert.equal(root.dataset.hostChrome, undefined);
  assert.equal(root.vars['--host-controls-end'], '0px');
});

test('нет поля chrome, мусор и выход за пределы — ничего не меняется', () => {
  for (const payload of [
    null, {}, { chrome: null }, { chrome: 'x' },
    { chrome: { end: -1, top: 10 } },
    { chrome: { end: 9999, top: 10 } },
    { chrome: { end: 10, top: 500 } },
    { chrome: { end: 'abc', top: 10 } },
    { chrome: { end: '1px;color:red', top: 10 } }
  ]) {
    const root = fakeRoot();
    assert.equal(applyHostChrome(payload, root), false);
    assert.deepEqual(root.vars, {});
  }
});
