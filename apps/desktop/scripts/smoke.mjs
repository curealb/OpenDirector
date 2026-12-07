import { access, chmod, copyFile, mkdir, mkdtemp, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { delimiter, dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createLargeVideo } from './large-video.mjs';
import { execFileSync, spawn } from 'node:child_process';

const binary = process.argv[2];
if (!binary) throw new Error('Usage: node scripts/smoke.mjs /path/to/packaged/OpenDirector');
const directory = await realpath(await mkdtemp(join(tmpdir(), 'opendirector-desktop-')));
let logOffset = 0;
let previous;
let mediaProject;
let sidebarOpen = false;
let largeVideo;
try {
 const runtime = resolve(dirname(binary), process.platform === 'darwin' ? '../Resources/runtime' : 'resources/runtime');
 const { python } = JSON.parse(await readFile(join(runtime, 'manifest.json'), 'utf8'));
 const pythonBinary = join(runtime, python);
 // Give the isolated smoke process a real installed harness for the welcome flow.
 const harnessBin = execFileSync(pythonBinary, ['-I', '-B', '-X', 'utf8', '-c',
  'from opendirector.installation import BUNDLED; print(BUNDLED / "bin")'], { encoding: 'utf8' }).trim();
 await access(join(harnessBin, process.platform === 'win32' ? 'opencode.exe' : 'opencode'));
 await access(join(runtime, 'bin/LICENSE.three.txt'));
 execFileSync(pythonBinary, ['-I', '-B', '-X', 'utf8', '-c',
  'from opendirector.installation import web_root; w = web_root() / "assets/motion-templates"; assert (w / "three.min.js").is_file() and "three.js authors" in (w / "LICENSE").read_text(encoding="utf-8")'], { encoding: 'utf8' });
 execFileSync(pythonBinary, ['-I', '-B', '-X', 'utf8', '-c', [
  'from pathlib import Path',
  'from opendirector.infrastructure.model_configs import ModelConfigs',
  'import sys',
  'ModelConfigs(Path(sys.argv[1])).save("image", "http://127.0.0.1:1/v1", "desktop-smoke-image", "",',
  '    connection_type="self_hosted", protocol="openai", auth_mode="none", capability_auto_check=False)',
 ].join('\n'), join(directory, 'workspace')]);
 const video = process.platform === 'win32'
  ? await createLargeVideo(join(directory, 'large-video.mp4'))
  : null;
 const fixtures = [
  ['desktop-drop.mp4', '../../../tests/fixtures/timeline-text/visual-a.mp4'],
  ['desktop-drop.wav', '../../../tests/fixtures/timeline-text/audio-a.wav'],
  ['desktop-drop.png', '../../../src/assets/open_director_logo.png'],
  ['desktop-welcome.wav', '../../../tests/fixtures/timeline-text/audio-b.wav'],
 ];
 for (const [name, source] of fixtures) {
  await copyFile(fileURLToPath(new URL(source, import.meta.url)), join(directory, name));
 }
 let userShellEnv = {};
 if (process.platform !== 'win32') {
  const shellHome = join(directory, 'smoke-home');
  const userCliBin = join(directory, 'smoke-user-cli-bin');
  const userInterpBin = join(directory, 'smoke-user-interp-bin');
  await mkdir(shellHome, { recursive: true });
  await mkdir(userCliBin, { recursive: true });
  await mkdir(userInterpBin, { recursive: true });
  const interp = join(userInterpBin, 'od-smoke-node');
  await writeFile(interp, `#!/bin/sh\nexec "${pythonBinary}" -I -B "$@"\n`, 'utf8');
  await chmod(interp, 0o755);
  const piShim = join(userCliBin, 'pi');
  await writeFile(piShim, [
   '#!/usr/bin/env od-smoke-node',
   'import sys',
   'args = sys.argv[1:]',
   'if "--version" in args:',
   '    print("1.8.0")',
   '    raise SystemExit(0)',
   'if "--list-models" in args:',
   '    print("provider model context max-out thinking images")',
   '    print("smoke smoke-model 1M 32K yes no")',
   '    raise SystemExit(0)',
   'if args[:2] == ["auth", "check"]:',
   '    raise SystemExit(0)',
   'raise SystemExit(1)',
  ].join('\n') + '\n', 'utf8');
  await chmod(piShim, 0o755);
  const profile = `export PATH="${harnessBin}:${userCliBin}:${userInterpBin}:$PATH"\n`;
  for (const name of ['.zshrc', '.zprofile', '.profile', '.bashrc', '.bash_profile']) {
   await writeFile(join(shellHome, name), profile, 'utf8');
  }
  userShellEnv = {
   PATH: '/usr/bin:/bin:/usr/sbin:/sbin',
   SHELL: process.platform === 'darwin' ? '/bin/zsh' : '/bin/sh',
   ...(process.platform === 'darwin' ? { ZDOTDIR: shellHome } : { ENV: join(shellHome, '.profile') }),
   OPENDIRECTOR_DESKTOP_SMOKE_USER_PATH: '1',
  };
 }
 for (let attempt = 0; attempt < 3; attempt++) {
  const child = spawn(binary, ['--smoke'], {
    env: {
      ...process.env,
      PATH: [harnessBin, process.env.PATH].filter(Boolean).join(delimiter),
      ...userShellEnv,
      OPENCODE_DISABLE_MODELS_FETCH: '1',
      OPENCODE_PURE: '1',
      OPENDIRECTOR_DESKTOP_DATA: directory,
      OPENDIRECTOR_DESKTOP_SMOKE_LARGE_VIDEO: video ? JSON.stringify(video) : '',
      OPENDIRECTOR_DESKTOP_SMOKE_MEDIA_PROJECT: mediaProject ?? '',
      OPENDIRECTOR_DESKTOP_SMOKE_DELETE: attempt === 2 ? '1' : '',
      OPENDIRECTOR_DESKTOP_SMOKE_SIDEBAR: attempt === 0 ? 'open' : 'closed',
    },
    stdio: 'inherit',
  });
  const timeout = setTimeout(() => child.kill('SIGKILL'), 90_000);
  const result = await new Promise((resolve, reject) => {
    child.once('error', reject);
    child.once('close', resolve);
  }).finally(() => clearTimeout(timeout));
  const log = await readFile(join(directory, 'logs/desktop.log'), 'utf8');
  const latest = log.slice(logOffset).split('\n').findLast(line => line.startsWith('smoke {'));
  logOffset = log.length;
  if (result !== 0 || !latest) throw new Error(`Packaged desktop smoke failed on launch ${attempt + 1} (${result}):\n${log}`);
  const receipt = JSON.parse(latest.slice(6));
  if (process.platform !== 'win32') {
    if (receipt.inheritedUserPath?.status !== 'ready' || !receipt.inheritedUserPath?.models?.includes('smoke/smoke-model')) {
      throw new Error(`Desktop Host did not inherit user shell PATH: ${JSON.stringify(receipt.inheritedUserPath)}`);
    }
  }
  if (!receipt.mediaDrop || (mediaProject && receipt.mediaDrop !== mediaProject)) throw new Error('Desktop media drop was not verified');
  if (attempt === 0 && !receipt.videoFullscreen) throw new Error('Desktop video fullscreen was not verified');
  mediaProject = receipt.mediaDrop;
  if (video) {
    if (!receipt.largeVideo || (largeVideo && JSON.stringify(largeVideo) !== JSON.stringify(receipt.largeVideo)))
      throw new Error('Large video node or asset identity changed across launches');
    largeVideo = receipt.largeVideo;
  }
  if (receipt.sidebarInitiallyOpen !== sidebarOpen) throw new Error('Sidebar default or restored state is incorrect');
  sidebarOpen = receipt.sidebarFinallyOpen;
  const current = receipt.projectIds;
  if (previous && JSON.stringify(previous) !== JSON.stringify(current)) throw new Error('Reopening changed the project identities');
  previous = current;
 }
  process.stdout.write('Packaged first run, canvas, media drag-and-drop, video fullscreen, authenticated API, isolation, both locales, hidden-window Host, reopen and sidebar preferences: passed\n');
} finally { await rm(directory, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 }); }
