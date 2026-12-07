import { test } from 'node:test';
import assert from 'node:assert/strict';
import { chmod, mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { buildHostEnv, extractShellPath, mergePath, resolveHostEnv, resolveUserShellPath } from '../src/environment.mjs';

test('extractShellPath ignores noisy rc output and extracts exported PATH', () => {
  const output = [
    'Welcome to zsh!',
    '__OPENDIRECTOR_PATH_START__',
    'HOME=/Users/tester',
    'PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin',
    'SHELL=/bin/zsh',
    '__OPENDIRECTOR_PATH_END__',
    'trailing noise',
  ].join('\n');
  assert.equal(extractShellPath(output), '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin');
  assert.equal(extractShellPath('no markers at all'), null);
  assert.equal(extractShellPath('__OPENDIRECTOR_PATH_START__\nHOME=/tmp\n__OPENDIRECTOR_PATH_END__'), null);
});

test('mergePath deduplicates entries while preserving precedence across platforms', () => {
  assert.equal(
    mergePath(['/app/bin', '/opt/homebrew/bin:/app/bin:/usr/bin', undefined, '', '/usr/bin:/bin'], { platform: 'darwin' }),
    '/app/bin:/opt/homebrew/bin:/usr/bin:/bin',
  );
  assert.equal(
    mergePath(['C:\\App\\bin', 'C:\\Tools;c:\\app\\bin;C:\\Windows\\System32', 'C:\\TOOLS'], { platform: 'win32' }),
    'C:\\App\\bin;C:\\Tools;C:\\Windows\\System32',
  );
});

test('buildHostEnv avoids undefined PATH and normalizes Windows Path casing', () => {
  const posixEnv = buildHostEnv({
    runtimeBin: '/app/runtime/bin',
    workspace: '/tmp/workspace',
    platform: 'darwin',
    env: { HOME: '/Users/tester' },
    userPath: '/opt/homebrew/bin:/usr/bin',
  });
  assert.equal(posixEnv.OPENDIRECTOR_ROOT, '/tmp/workspace');
  assert.equal(posixEnv.PATH, '/app/runtime/bin:/opt/homebrew/bin:/usr/bin');
  assert.equal(posixEnv.PATH.includes('undefined'), false);

  const winEnv = buildHostEnv({
    runtimeBin: 'C:\\App\\bin',
    workspace: 'C:\\Workspace',
    platform: 'win32',
    env: { Path: 'C:\\Tools;C:\\Windows\\System32', PATH: 'C:\\Extra' },
  });
  const pathKeys = Object.keys(winEnv).filter(key => key.toLowerCase() === 'path');
  assert.equal(pathKeys.length, 1);
  assert.equal(winEnv[pathKeys[0]], 'C:\\App\\bin;C:\\Tools;C:\\Windows\\System32;C:\\Extra');
});

test('resolveUserShellPath skips shell probing on Windows', async () => {
  let called = false;
  const result = await resolveUserShellPath({
    platform: 'win32',
    probe: async () => { called = true; return ''; },
  });
  assert.equal(result, null);
  assert.equal(called, false);
});

test('resolveUserShellPath falls back from interactive to login shell and logs on total failure', async () => {
  const attempts = [];
  const resolved = await resolveUserShellPath({
    platform: 'darwin',
    env: { SHELL: '/bin/zsh' },
    probe: async (shell, args) => {
      attempts.push([shell, args[0]]);
      if (args[0] === '-ilc') throw new Error('timed out');
      return '__OPENDIRECTOR_PATH_START__\nPATH=/opt/homebrew/bin:/usr/bin\n__OPENDIRECTOR_PATH_END__\n';
    },
  });
  assert.equal(resolved, '/opt/homebrew/bin:/usr/bin');
  assert.deepEqual(attempts, [['/bin/zsh', '-ilc'], ['/bin/zsh', '-lc']]);

  const logs = [];
  const failed = await resolveUserShellPath({
    platform: 'linux',
    env: { SHELL: '/bin/sh' },
    probe: async () => { throw new Error('boom'); },
    log: { write: line => logs.push(line) },
  });
  assert.equal(failed, null);
  assert.equal(logs.length, 1);
  assert.match(logs[0], /boom/);
});

test('resolveHostEnv inherits user shell PATH under Finder-like minimal PATH for split-dir shebang CLIs', { skip: process.platform === 'win32' }, async () => {
  const root = await mkdtemp(join(tmpdir(), 'od-env-gate-'));
  const runtimeBin = join(root, 'runtime-bin');
  const cliDir = join(root, 'cli-bin');
  const interpDir = join(root, 'interp-bin');
  const shellHome = join(root, 'home');
  const workspace = join(root, 'workspace');
  try {
    for (const dir of [runtimeBin, cliDir, interpDir, shellHome, workspace]) {
      await mkdir(dir, { recursive: true });
    }
    const interp = join(interpDir, 'od-fake-node');
    await writeFile(interp, '#!/bin/sh\necho "interp-ok:$1"\n', 'utf8');
    await chmod(interp, 0o755);

    const cli = join(cliDir, 'pi');
    await writeFile(cli, '#!/usr/bin/env od-fake-node\n', 'utf8');
    await chmod(cli, 0o755);

    const profile = `echo "rc banner noise"\nexport PATH="${cliDir}:${interpDir}:$PATH"\n`;
    for (const file of ['.zshrc', '.zprofile', '.profile', '.bashrc', '.bash_profile']) {
      await writeFile(join(shellHome, file), profile, 'utf8');
    }

    const minimalPath = '/usr/bin:/bin:/usr/sbin:/sbin';
    const brokenRun = spawnSync(cli, ['--version'], {
      env: { PATH: `${runtimeBin}:${minimalPath}` },
      encoding: 'utf8',
    });
    assert.equal(brokenRun.status, 127);

    const shell = process.platform === 'darwin' ? '/bin/zsh' : '/bin/sh';
    const hostEnv = await resolveHostEnv({
      runtimeBin,
      workspace,
      platform: process.platform,
      env: {
        HOME: shellHome,
        ZDOTDIR: shellHome,
        ENV: join(shellHome, '.profile'),
        SHELL: shell,
        PATH: minimalPath,
      },
      timeoutMs: 5000,
    });
    assert.equal(hostEnv.PATH.split(':')[0], runtimeBin);
    assert.equal(hostEnv.PATH.split(':').includes(cliDir), true);
    assert.equal(hostEnv.PATH.split(':').includes(interpDir), true);

    const inheritedRun = spawnSync(cli, ['--version'], {
      env: hostEnv,
      encoding: 'utf8',
    });
    assert.equal(inheritedRun.status, 0, inheritedRun.stderr);
    assert.match(inheritedRun.stdout, /^interp-ok:/);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
