import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, readFile, realpath, rm, open } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { randomUUID } from 'node:crypto';
import { setTimeout as delay } from 'node:timers/promises';
import { spawnSync } from 'node:child_process';
import desktop from '../package.json' with { type: 'json' };
import { createUpdates } from '../src/updates.mjs';
import { Host } from '../src/host.mjs';

test('Desktop packaging uses the shared OpenDirector logo', async () => {
  const project = new URL('../', import.meta.url);
  const logo = new URL('../web/src/assets/open_director_logo.png', project);
  assert.equal(await realpath(new URL(desktop.build.icon, project)), await realpath(logo));
});

const runtime = process.env.OPENDIRECTOR_DESKTOP_RUNTIME;
const executable = process.env.OPENDIRECTOR_DESKTOP_EXECUTABLE ?? (runtime && resolve(runtime, '../..',
  process.platform === 'darwin' ? 'MacOS/OpenDirector' : process.platform === 'win32' ? 'OpenDirector.exe' : 'opendirector-desktop'));
test('Packaged Python serves local web and API, writes discovery file, inspects work and stops on EOF', { skip: !runtime }, async () => {
  const root = resolve(runtime);
  const manifest = JSON.parse(await readFile(join(root, 'manifest.json'), 'utf8'));
  const directory = await mkdtemp(join(tmpdir(), 'od-host-'));
  const file = await open(join(directory, 'host.log'), 'w');
  const log = file.createWriteStream({ autoClose: false });
  let host;
  try {
    const updates = createUpdates({ current: manifest.application, packaged: true, directory, log() {}, notify() {} });
    const snapshot = updates.snapshot;
    const prefix = '修复当前版本支持。'.padEnd(8191, 'a');
    updates.snapshot = async () => ({ ...await snapshot(), notes: prefix + '🚀' });
    host = new Host({ python: join(root, manifest.python), directory, updates,
      env: { ...process.env, OPENDIRECTOR_DESKTOP_EXECUTABLE: executable, OPENDIRECTOR_ROOT: directory, PATH: join(root, 'bin') }, log,
      onExit: () => {} });
    const ready = await host.ready;
    assert.equal(ready.runtime.agent, desktop.devDependencies['@earendil-works/pi-coding-agent']);
    assert.equal((await fetch(host.url + '/')).status, 200);
    assert.equal((await fetch(host.url + '/api/health')).status, 403);
    const discovery = JSON.parse(await readFile(join(directory, '.opendirector/server.json'), 'utf8'));
    assert.equal(discovery.url, host.url);
    assert.equal(discovery.mode, 'desktop');
    const response = await fetch(host.url + '/api/health', { headers: {
      'X-OpenDirector-Request': '1' } });
    assert.deepEqual(await response.json(), { status: 'ok' });
    const headers = { 'X-OpenDirector-Request': '1', 'Content-Type': 'application/json' };
    const state = await (await fetch(host.url + '/api/updates', { headers })).json();
    assert.equal(state.notes, prefix + '\uFFFD');
    assert.equal((await fetch(host.url + '/api/health', { headers })).status, 200);
    assert.equal(state.current, manifest.application);
    assert.equal(state.installation, 'desktop');
    assert.equal(state.automatic, true);
    const change = await fetch(host.url + '/api/updates/automatic', {
      headers, method: 'POST', body: JSON.stringify({ enabled: false }),
    });
    assert.equal(change.status, 200);
    assert.equal((await updates.snapshot()).automatic, false);
    const threeLicense = await fetch(host.url + '/assets/motion-templates/LICENSE');
    assert.equal(threeLicense.status, 200);
    assert.match(await threeLicense.text(), /three\.js authors/);
    const ownSession = randomUUID();
    const otherSession = randomUUID();
    host.registerSession(ownSession);
    for (const [session, name] of [[ownSession, 'Owned'], [otherSession, 'Other']]) {
      const projectId = randomUUID();
      const headers = { 'X-OpenDirector-Request': '1',
        'X-OpenDirector-Session': session, 'Content-Type': 'application/json' };
      const response = await fetch(host.url + `/api/creation/projects/${projectId}/commands`, {
        method: 'POST', headers, body: JSON.stringify({ commandId: randomUUID(), projectId,
          type: 'project.create', expectedVersions: [], payload: { name } }),
      });
      assert.equal(response.status, 200, await response.text());
      assert.equal((await fetch(host.url + `/api/creation/projects/${projectId}/open`, { method: 'POST', headers })).status, 200);
    }
    const work = await host.inspect();
    assert.equal(work.agents + work.generations + work.tools, 0);
    host.stopping = true;
    host.child.stdin.end();
    const deadline = setTimeout(() => host.child.kill('SIGKILL'), 20_000);
    try { assert.equal(await host.closed, 0); } finally { clearTimeout(deadline); }
    const inspection = spawnSync(join(root, manifest.python), ['-I', '-B', '-c', "import sqlite3,sys,json; db=sqlite3.connect(sys.argv[1]); print(json.dumps([r[0] for r in db.execute('SELECT id FROM sessions')]))", join(directory, '.opendirector/catalog.sqlite3')], { encoding: 'utf8' });
    assert.equal(inspection.status, 0, inspection.stderr);
    const sessions = JSON.parse(inspection.stdout);
    assert.equal(sessions.includes(ownSession), false);
    assert.equal(sessions.includes(otherSession), true);
  } finally {
    await host?.stop();
    log.end();
    await file.close();
    await rm(directory, { force: true, recursive: true });
  }
});

test('Packaged migration detects the legacy catalog and publishes only after confirmation', { skip: !runtime }, async () => {
  const root = resolve(runtime);
  const manifest = JSON.parse(await readFile(join(root, 'manifest.json'), 'utf8'));
  const python = join(root, manifest.python);
  const directory = await realpath(await mkdtemp(join(tmpdir(), 'od-host-migration-')));
  const logFile = await open(join(directory, 'host.log'), 'w');
  const log = logFile.createWriteStream({ autoClose: false });
  const home = join(directory, 'home');
  const env = { ...process.env, OPENDIRECTOR_DESKTOP_EXECUTABLE: executable, HOME: home, USERPROFILE: home,
    APPDATA: join(home, 'AppData'), XDG_CONFIG_HOME: join(home, '.config'), PATH: join(root, 'bin') };
  delete env.OPENDIRECTOR_ROOT;
  delete env.OPENDIRECTOR_DESKTOP_DATA;
  let host;
  try {
    const legacy = spawnSync(python, ['-I', '-B', '-c', [
      'from uuid import uuid4',
      'from opendirector.domain.creation.commands import parse_command',
      'from opendirector.infrastructure.creation_projects import CreationProjects',
      'from opendirector.infrastructure.local_projects import LocalProjects',
      'from opendirector.installation import legacy_workspace',
      'from opendirector.wiring import configure_runtime',
      'configure_runtime()',
      'old = CreationProjects(LocalProjects(legacy_workspace()))',
      "command = parse_command(dict(type='project.create', projectId=uuid4(), commandId=uuid4(), payload={'name': 'Upgrade fixture'}))",
      "assert old.execute(command).status == 'applied'",
      'print(old.root / "Upgrade fixture" / "project.json")',
    ].join('\n')], { env, encoding: 'utf8' });
    assert.equal(legacy.status, 0, legacy.stderr);
    const original = await readFile(legacy.stdout.trim());
    host = new Host({ python, directory, env, log, port: 0, onExit: () => {} });
    const ready = await host.ready;
    assert.equal(ready.workspace, join(home, '.opendirector'));
    const preview = await host.migration();
    assert.equal(preview.total, 1, JSON.stringify(preview));
    assert.equal(preview.blocker, null, JSON.stringify(preview));
    const destination = join(ready.workspace, 'projects', 'Upgrade fixture', 'project.json');
    await assert.rejects(readFile(destination), { code: 'ENOENT' });

    assert.equal((await host.migration('/start', {})).phase, 'running');
    let result;
    const deadline = Date.now() + 10_000;
    do {
      await delay(100);
      result = await host.migration('/status');
    } while (result.phase === 'running' && Date.now() < deadline);
    assert.equal(result.phase, 'finished', JSON.stringify(result));
    assert.equal(result.results[0].status, 'copied', JSON.stringify(result));
    assert.deepEqual(await readFile(destination), original);
    assert.deepEqual(await readFile(legacy.stdout.trim()), original);
    assert.equal((await host.migration()).total, 0);
  } finally {
    await host?.stop();
    log.end();
    await logFile.close();
    await rm(directory, { recursive: true, force: true });
  }
});
