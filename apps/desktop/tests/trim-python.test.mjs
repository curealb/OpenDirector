import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { trimMacPython, trimWindowsPython } from '../scripts/trim-python.mjs';

test('private macOS Python drops installer tools and redundant files while retaining runtime data', t => {
  const root = mkdtempSync(join(tmpdir(), 'od-python-'));
  t.after(() => rmSync(root, { force: true, recursive: true }));
  const lib = 'lib/python3.12/';
  const site = lib + 'site-packages/';
  const notice = site + 'pip-25.3.dist-info/licenses/LICENSE.txt';
  const drop = [
    'bin/pip3', 'lib/libtk8.6.dylib', lib + 'idlelib/main.py', lib + 'ensurepip/_bundled/pip.whl',
    site + 'pip/__init__.py', notice, site + 'numpy/_core/tests/test_numbers.py',
    site + 'fontTools/misc/bezierTools.c', lib + '__pycache__/os.cpython-312.pyc',
  ];
  const keep = [
    lib + 'os.py', lib + '__pycache__/only.cpython-312.pyc', site + 'numpy/testing/__init__.py',
    site + 'fontTools/misc/bezierTools.py', site + 'fontTools/misc/bezierTools.so',
    site + 'fontTools/misc/only.c', site + 'opendirector/tests/data', site + 'pipelines/__init__.py',
  ];
  for (const path of [...drop, ...keep]) {
    mkdirSync(dirname(join(root, path)), { recursive: true });
    writeFileSync(join(root, path), path);
  }
  trimMacPython(root);
  for (const path of drop) assert.equal(existsSync(join(root, path)), false, path);
  for (const path of keep) assert.equal(readFileSync(join(root, path), 'utf8'), path);
  assert.equal(readFileSync(join(root, 'share/licenses', notice), 'utf8'), notice);
});

test('private Windows Python keeps native dependencies, application scripts and license files', t => {
  const root = mkdtempSync(join(tmpdir(), 'od-python-win-'));
  t.after(() => rmSync(root, { force: true, recursive: true }));
  const site = 'Lib/site-packages/';
  const notices = ['tcl/tcl8.6/license.terms', site + 'pip-26.3.dist-info/licenses/LICENSE.txt'];
  const drop = [
    'Scripts/pip3.12.exe', 'DLLs/tcl86t.dll', 'DLLs/tk86t.dll', 'DLLs/_tkinter.pyd',
    'tcl/tk8.6/tk.tcl', 'Lib/tkinter/__init__.py', 'Lib/idlelib/main.py', 'Lib/ensurepip/_bundled/pip.whl',
    'Lib/__pycache__/os.cpython-312.pyc', site + 'pip/__init__.py', site + 'numpy/_core/tests/test_numbers.py',
    ...notices,
  ];
  const keep = [
    'python.exe', 'python312.dll', 'vcruntime140.dll', 'DLLs/_ssl.pyd', 'DLLs/sqlite3.dll',
    'Scripts/opendirector.exe', 'Scripts/yt-dlp.exe', 'Lib/os.py', 'Lib/__pycache__/only.cpython-312.pyc',
    site + 'numpy/testing/__init__.py', site + 'numpy.libs/openblas.dll', site + 'PIL/_imaging.cp312-win_amd64.pyd',
  ];
  for (const path of [...drop, ...keep]) {
    mkdirSync(dirname(join(root, path)), { recursive: true });
    writeFileSync(join(root, path), path);
  }
  trimWindowsPython(root);
  for (const path of drop) assert.equal(existsSync(join(root, path)), false, path);
  for (const path of keep) assert.equal(readFileSync(join(root, path), 'utf8'), path);
  for (const path of notices) assert.equal(readFileSync(join(root, 'share/licenses', path), 'utf8'), path);
});

test('trimming never follows a directory link outside the distribution', t => {
  const root = mkdtempSync(join(tmpdir(), 'od-python-link-'));
  t.after(() => rmSync(root, { force: true, recursive: true }));
  mkdirSync(join(root, 'dist/lib'), { recursive: true });
  mkdirSync(join(root, 'external'));
  writeFileSync(join(root, 'external/data'), 'preserve');
  symlinkSync(join(root, 'external'), join(root, 'dist/lib/tk8.6'), 'junction');
  trimMacPython(join(root, 'dist') + '/');
  assert.equal(readFileSync(join(root, 'external/data'), 'utf8'), 'preserve');
});
