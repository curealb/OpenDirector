import { existsSync, mkdirSync, readdirSync, renameSync, rmSync, rmdirSync } from 'node:fs';
import { dirname, join, relative, resolve } from 'node:path';

export function trimMacPython(distribution) {
  trimPython(distribution, 'lib/python3.12/', [
    'bin/pip', 'bin/pip3', 'bin/pip3.12', 'bin/idle3', 'bin/idle3.12',
    'lib/tcl8', 'lib/tcl8.6', 'lib/tk8.6', 'lib/itcl4.2.4', 'lib/thread2.8.9',
    'lib/libtcl8.6.dylib', 'lib/libtk8.6.dylib',
    'lib/python3.12/lib-dynload/_tkinter.cpython-312-darwin.so',
  ]);
}

export function trimWindowsPython(distribution) {
  trimPython(distribution, 'Lib/', [
    'Scripts/pip.exe', 'Scripts/pip3.exe', 'Scripts/pip3.12.exe',
    'tcl', 'DLLs/tcl86t.dll', 'DLLs/tk86t.dll', 'DLLs/_tkinter.pyd',
  ]);
}

function canOmit(root, file, packages, unused) {
  const path = relative(root, file).replaceAll('\\', '/');
  if (unused.some(item => path === item || path.startsWith(item + '/'))) return true;
  const cache = path.match(/^(.*)\/__pycache__\/(.+)\.cpython-312(?:\.opt-\d+)?\.pyc$/);
  if (cache) return existsSync(join(root, cache[1], cache[2] + '.py'));
  if (!path.startsWith(packages)) return false;
  const name = path.slice(packages.length);
  return /^pip-[\d.]+\.dist-info\//.test(name)
    || /^numpy\/(.*\/)?tests\//.test(name)
    || (name.startsWith('fontTools/') && name.endsWith('.c') && existsSync(file.slice(0, -2) + '.py'));
}

function trimPython(distribution, stdlib, extras) {
  const packages = stdlib + 'site-packages/';
  const unused = [...extras, stdlib + 'tkinter', stdlib + 'idlelib', stdlib + 'ensurepip', packages + 'pip'];
  const root = resolve(distribution);
  function prune(dir) {
    const entries = readdirSync(dir, { withFileTypes: true });
    let removed = 0;
    for (const entry of entries) {
      const file = join(dir, entry.name);
      if (entry.isDirectory()) {
        if (!prune(file)) continue;
        rmdirSync(file);
      } else if (!canOmit(root, file, packages, unused)) {
        continue;
      } else if (/^(licen[cs]e|copying|copyright|notice)/i.test(entry.name)) {
        const destination = join(root, 'share/licenses', relative(root, file));
        mkdirSync(dirname(destination), { recursive: true });
        renameSync(file, destination);
      } else {
        rmSync(file);
      }
      removed++;
    }
    return removed > 0 && removed === entries.length;
  }
  prune(root);
}
