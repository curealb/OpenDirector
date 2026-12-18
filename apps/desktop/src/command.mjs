import { constants } from 'node:fs';
import { access, link, lstat, mkdir, mkdtemp, open, readlink, rename, rmdir, stat, symlink, unlink, writeFile } from 'node:fs/promises';
import { delimiter, dirname, isAbsolute, join, normalize, sep } from 'node:path';

export async function registerCommand({ destination, launcher }) {
  await mkdir(dirname(destination), { recursive: true });
  const windows = process.platform === 'win32';
  const script = `@"${launcher}" %*\r\n`;
  try {
    if (windows) await writeFile(destination, script, { flag: 'wx' });
    else await symlink(launcher, destination);
    return 'installed';
  } catch (error) {
    if (error.code !== 'EEXIST') throw error;
  }

  const matches = await readCommandEntry(destination).then(entry => entry?.target === launcher, () => false);
  if (matches) return 'already_installed';
  throw new Error('command_collision');
}

export const commandPath = home => join(home, '.local', 'bin', process.platform === 'win32' ? 'opendirector.cmd' : 'opendirector');

const launcherSuffix = process.platform === 'win32'
  ? join('resources', 'runtime', 'bin', 'opendirector.cmd').toLowerCase()
  : join('OpenDirector.app', 'Contents', 'Resources', 'runtime', 'bin', 'opendirector');

export function comparableCommandPath(path) {
  const normalized = normalize(path);
  return process.platform === 'win32' ? normalized.toLowerCase() : normalized;
}

async function readCommandEntry(path) {
  try {
    if (process.platform === 'win32') return await readWindowsCommand(path);
    const stat = await lstat(path);
    const target = stat.isSymbolicLink() ? await readlink(path) : null;
    return { stat, target };
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
    return null;
  }
}

export async function readWindowsCommand(path) {
  const file = await open(path, 'r').catch(error => {
    if (!['EACCES', 'EPERM', 'EISDIR', 'ENOENT', 'ELOOP'].includes(error.code)) throw error;
    return null;
  });
  try {
    const stat = await lstat(path);
    if (!file || !stat.isFile() || stat.size > 4096) return { stat, target: null };
    const opened = await file.stat();
    if (opened.dev !== stat.dev || opened.ino !== stat.ino || opened.size !== stat.size) throw new Error('command_changed');
    const buffer = Buffer.alloc(stat.size + 1);
    const { bytesRead } = await file.read(buffer);
    if (bytesRead !== stat.size) throw new Error('command_changed');
    const script = buffer.toString('utf8', 0, bytesRead);
    const target = /^@"([^"\r\n]+)" %\*\r\n$/.exec(script)?.[1] ?? null;
    return { stat, target };
  } finally {
    await file?.close();
  }
}

export async function inspectCommand({ destination, launcher }) {
  const entry = await readCommandEntry(destination);
  if (!entry) return { status: 'missing', entry };

  const target = entry.target;
  if (!target || !isAbsolute(target)) return { status: 'occupied', entry };
  const normalized = comparableCommandPath(target);
  if (normalized === comparableCommandPath(launcher)) return { status: 'installed', entry };
  const owned = normalized.endsWith(sep + launcherSuffix);
  return { status: owned ? 'outdated' : 'occupied', entry };
}

export async function findCommand(searchPath, executableExtensions = process.env.PATHEXT) {
  if (!searchPath) return null;
  const names = process.platform === 'win32'
    ? (executableExtensions || '.COM;.EXE;.BAT;.CMD').split(';').filter(Boolean).map(ext => 'opendirector' + ext.toLowerCase())
    : ['opendirector'];
  for (const raw of searchPath.split(delimiter)) {
    const directory = process.platform === 'win32' ? raw.replace(/^"(.*)"$/, '$1') : raw;
    if (!isAbsolute(directory)) continue;
    for (const name of names) {
      const candidate = join(directory, name);
      try {
        if (!(await stat(candidate)).isFile()) continue;
        await access(candidate, constants.X_OK);
        return candidate;
      } catch (error) {
        if (!['ENOENT', 'ENOTDIR', 'EACCES', 'EPERM', 'ELOOP'].includes(error.code)) throw error;
      }
    }
  }
  return null;
}

function sameEntry(first, second) {
  return first && second && first.stat.dev === second.stat.dev && first.stat.ino === second.stat.ino &&
    first.stat.mode === second.stat.mode && first.stat.size === second.stat.size &&
    first.stat.mtimeMs === second.stat.mtimeMs && first.target === second.target;
}

export async function changeCommand(options, action, confirmed) {
  const { destination, launcher } = options;
  if (!['repair', 'remove'].includes(action) || !['installed', 'outdated'].includes(confirmed.status)) {
    throw new Error('command_changed');
  }
  const current = await inspectCommand(options);
  if (current.status !== confirmed.status || !sameEntry(current.entry, confirmed.entry)) {
    throw new Error('command_changed');
  }

  if (action === 'repair') await access(launcher, constants.X_OK);

  const recovery = await mkdtemp(join(dirname(destination), '.opendirector-command-'));
  const saved = join(recovery, 'previous');
  let moved = false;
  try {
    await rename(destination, saved);
    moved = true;
    const entry = await readCommandEntry(saved);
    if (!sameEntry(entry, current.entry)) throw new Error('command_changed');
    if (action === 'repair') await registerCommand(options);
  } catch (error) {
    if (moved) {
      try {
        const stat = await lstat(saved);
        if (stat.isSymbolicLink()) await symlink(await readlink(saved), destination);
        else await link(saved, destination);
        await unlink(saved);
        moved = false;
      } catch (restoreError) {
        throw new Error('command_recovery', { cause: { recovery, error, restoreError } });
      }
    }
    throw error;
  } finally {
    if (!moved) await rmdir(recovery);
  }
  await unlink(saved);
  await rmdir(recovery);
}
