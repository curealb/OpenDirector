import { test } from 'node:test';
import assert from 'node:assert/strict';
import { permissionGranted } from '../src/permissions.mjs';

const app = 'opendirector://app/';
const allowed = ['clipboard-sanitized-write'];

test('The application page receives the clipboard permission its controls use', () => {
  for (const permission of allowed) {
    assert.equal(permissionGranted(permission, app), true, permission);
    assert.equal(permissionGranted(permission, 'opendirector://app/canvas?x=1'), true, permission);
    assert.equal(permissionGranted(permission, 'opendirector://app'), true, permission);
  }
});

test('Clipboard reads stay denied while sanitized writes are granted', () => {
  assert.equal(permissionGranted('clipboard-read', app), false);
  assert.equal(permissionGranted('clipboard-read', 'opendirector://app/canvas'), false);
  assert.equal(permissionGranted('clipboard-sanitized-write', app), true);
});

test('Other renderer permissions stay denied', () => {
  for (const permission of ['fullscreen', 'automatic-fullscreen', 'media', 'display-capture',
    'geolocation', 'notifications', 'midi', 'pointerLock', 'openExternal', 'fileSystem', 'serial',
    'usb', 'unknown', '']) {
    assert.equal(permissionGranted(permission, app), false, permission);
  }
});

test('The granted permissions do not extend to other origins', () => {
  for (const origin of ['https://example.com/', 'file:///C:/tmp/a.html', 'opendirector://other/',
    'opendirector://app:8080/', 'opendirector://app@evil.com/', 'opendirector://x.app/',
    '', undefined, null, 'null', 'not a url']) {
    for (const permission of allowed) {
      assert.equal(permissionGranted(permission, origin), false, `${permission} on ${String(origin)}`);
    }
  }
});
