import assert from 'node:assert/strict';
import { chmod, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { delimiter, dirname, join } from 'node:path';
import { test } from 'node:test';
import { changeCommand, commandPath, findCommand, inspectCommand, readWindowsCommand, registerCommand } from '../src/command.mjs';
import { showCommandGuide } from '../src/command-guide.mjs';
import { messages } from '../src/locale.mjs';

const windows = process.platform === 'win32';
const bundled = windows
  ? ['OpenDirector', 'resources', 'runtime', 'bin', 'opendirector.cmd']
  : ['OpenDirector.app', 'Contents', 'Resources', 'runtime', 'bin', 'opendirector'];

async function fixture(t) {
  const directory = await mkdtemp(join(tmpdir(), 'od-command-guide-'));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const destination = commandPath(directory);
  const launcher = join(directory, 'current', ...bundled);
  await mkdir(dirname(launcher), { recursive: true });
  await writeFile(launcher, 'launcher');
  await chmod(launcher, 0o755);
  return { directory, destination, launcher };
}

test('Repairs an old Desktop launcher and removes the command', async t => {
  const options = await fixture(t);
  const oldLauncher = join(options.directory, 'old', ...bundled);
  await registerCommand({ ...options, launcher: oldLauncher });
  const outdated = await inspectCommand(options);
  assert.equal(outdated.status, 'outdated');
  assert.equal(outdated.entry.target, oldLauncher);
  await changeCommand(options, 'repair', outdated);
  const repaired = await inspectCommand(options);
  assert.equal(repaired.status, 'installed');
  assert.equal(repaired.entry.target, options.launcher);
  await changeCommand(options, 'remove', repaired);
  assert.equal((await inspectCommand(options)).status, 'missing');
  assert.equal(await readFile(options.launcher, 'utf8'), 'launcher');
});

test('Preserves an unrelated command that replaces the confirmed Desktop entry', async t => {
  const options = await fixture(t);
  await registerCommand(options);
  const installed = await inspectCommand(options);
  await rm(options.destination);
  await writeFile(options.destination, 'external installation');
  await assert.rejects(changeCommand(options, 'remove', installed), /command_changed/);
  assert.equal((await inspectCommand(options)).status, 'occupied');
  assert.equal(await readFile(options.destination, 'utf8'), 'external installation');
});

test('Shows the command taking precedence and honors PATH order', async t => {
  const options = await fixture(t);
  await registerCommand(options);
  const other = commandPath(join(options.directory, 'external'));
  await mkdir(dirname(other), { recursive: true });
  await writeFile(other, 'external installation', { mode: 0o755 });
  const search = [dirname(other), dirname(options.destination)].join(delimiter);
  assert.equal(await findCommand(search, '.EXE;.CMD'), other);
  await rm(other);
  assert.equal(await findCommand(search, '.EXE;.CMD'), options.destination);
});

for (const [locale, text] of Object.entries(messages)) {
  test(`Desktop command guide installs and removes in ${locale}`, async t => {
    const options = await fixture(t);
    const responses = ['install', 'remove', 'close'];
    const dialogs = [];
    await showCommandGuide({
      ...options,
      text,
      env: { HOME: options.directory, USERPROFILE: options.directory },
      show: async dialog => {
        dialogs.push(dialog);
        const response = dialog.buttons.indexOf(text[responses.shift()]);
        assert.notEqual(response, -1);
        return { response };
      },
    });
    assert.deepEqual(dialogs.map(dialog => dialog.message), [
      text.commandMissing, text.commandInstalled, text.commandMissing,
    ]);
    assert.ok(dialogs[1].detail.includes(options.destination));
    assert.ok(dialogs[1].detail.includes(options.launcher));
    assert.ok(dialogs[1].buttons.includes(text.repair));
    assert.equal((await inspectCommand(options)).status, 'missing');
  });
}

test('Windows inspection accepts only a complete, bounded wrapper and releases the file', async t => {
  const { directory, launcher } = await fixture(t);
  const path = join(directory, 'command.cmd');
  const wrapper = '@"' + launcher + '" %*\r\n';
  await writeFile(path, wrapper);
  assert.equal((await readWindowsCommand(path)).target, launcher);
  await writeFile(path, wrapper + 'echo unrelated\r\n');
  assert.equal((await readWindowsCommand(path)).target, null);
  await writeFile(path, '@"' + 'x'.repeat(4096) + '" %*\r\n');
  assert.equal((await readWindowsCommand(path)).target, null);
  await rm(path);
  await mkdir(path);
  assert.equal((await readWindowsCommand(path)).target, null);
});
