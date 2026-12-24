import { withLease, withOperation, operationState } from './operations.js'
import { availableMirrors, downloadPolicy, selectSource, failedSource } from './sources.js'
import { findTool, privateTool } from './runtime-tools.js'
import { layout, servicePath, launchWindowsService, windowsService } from './local-runtime.js'
import {
  desktopCli,
  protectProjects,
  stoppedOffer,
  runningOffer,
  upgradeDesktop,
  desktopState,
  ensureDesktop,
  stopDesktop,
  uninstallDesktop,
} from './desktop-upgrade.js'
import {
  hostPlatform,
  installerSources,
  verifyUpgrade,
  installedVersion,
  localChecker,
  resolveWheel,
  uvEnvironment,
} from './updates.js'
import { projectLinks } from './projects.js'
import {
  lstatSync,
  mkdtempSync,
  rmSync,
  realpathSync,
  existsSync,
  readFileSync,
  mkdirSync,
  writeFileSync,
  renameSync,
} from 'node:fs'
import { rm } from 'node:fs/promises'
import { basename, delimiter, dirname, isAbsolute, join, relative, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'
import { homedir } from 'node:os'
import { createHash, randomUUID } from 'node:crypto'
import { execFile } from 'node:child_process'
import { promisify } from 'node:util'
import { setTimeout as delay } from 'node:timers/promises'
import { createServer } from 'node:net'

const home = homedir()
const pluginVersion = JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf8')).version
const root = join(process.env.DSH_HOME || join(home, '.dsh'), 'opendirector-connector')
const expand = (path) => resolve(path.replace(/^~(?=[\\/]|$)/, () => home))
const workspace = process.env.OPENDIRECTOR_ROOT
  ? expand(process.env.OPENDIRECTOR_ROOT)
  : process.env.OPENDIRECTOR_DESKTOP_DATA
    ? join(expand(process.env.OPENDIRECTOR_DESKTOP_DATA), 'workspace')
    : join(home, '.opendirector')
function runtimeRoot() {
  const id = read(join(root, 'active-runtime.json'))
  if (id == null) return root
  if (typeof id !== 'string' || !/^runtime-[a-zA-Z0-9]{6}$/.test(id)) throw Error('invalid')
  return join(root, id)
}
const binary = () => layout(runtimeRoot()).cli
const appBin = '/Applications/OpenDirector.app/Contents/Resources/runtime/bin'
const run = promisify(execFile)
function pythonEnv(source) {
  const child = { ...source }
  for (const key of Object.keys(child)) {
    if (key.toUpperCase() === 'PYTHONIOENCODING') delete child[key]
  }
  return { ...child, PYTHONIOENCODING: 'utf-8' }
}
const env = { ...process.env }
for (const key of Object.keys(env)) {
  if (key.toUpperCase() === 'PATH') delete env[key]
}
env.PATH = servicePath(home, appBin)
const config = resolve(
  process.env.OPENDIRECTOR_LOCAL_MODELS_ROOT || join(workspace, '.opendirector/local-inference'),
)
const missingTool = { uv: 'missingUv', ffmpeg: 'missingFfmpeg', ffprobe: 'missingFfprobe' }
async function toolCommand(tool, policy, progress) {
  const found = findTool(tool, env.PATH)
  if (found) return found
  if (policy) {
    phase = tool === 'uv' ? 'preparingUv' : 'preparingMedia'
    progress?.(phase)
  }
  const file = await privateTool(root, tool, Boolean(policy), { policy }).catch(() => {
    throw Error(tool === 'uv' ? 'uvSetupFailed' : 'mediaSetupFailed')
  })
  if (!file) throw Error(missingTool[tool])
  return file
}

async function mediaPath() {
  const dirs = []
  for (const tool of ['ffmpeg', 'ffprobe']) {
    if (!findTool(tool, env.PATH)) {
      const file = await privateTool(root, tool, false)
      if (file) dirs.push(dirname(file))
    }
  }
  return [...dirs, env.PATH].join(delimiter)
}

const preview = localChecker(async () =>
  resolveWheel(null, env.PATH, await toolCommand('uv'), downloadPolicy(config)),
)
let installingVersion
const localUpdates = localChecker(async () =>
  resolveWheel(runtimeRoot(), env.PATH, await toolCommand('uv'), downloadPolicy(config)),
)
const read = (file) => {
  try {
    return JSON.parse(readFileSync(file, 'utf8'))
  } catch (e) {
    if (e.code !== 'ENOENT') throw e
  }
}
function save(key, value) {
  mkdirSync(root, { recursive: true, mode: 0o700 })
  const path = join(root, key + '.json')
  writeFileSync(path + '.tmp', JSON.stringify(value), { mode: 0o600 })
  renameSync(path + '.tmp', path)
}
export function address(input, remote = false) {
  const url = new URL(input)
  const local = ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)
  if (
    url.username ||
    url.password ||
    url.search ||
    url.hash ||
    url.pathname !== '/' ||
    !((local && url.protocol === 'http:' && url.port) || (remote && url.protocol === 'https:'))
  )
    throw Error('address')
  return url.origin
}
function livePid(pid) {
  if (!Number.isSafeInteger(pid) || pid <= 1) return false
  try {
    process.kill(pid, 0)
    return true
  } catch (error) {
    return error.code !== 'ESRCH'
  }
}
export function discover() {
  try {
    const d = read(join(workspace, '.opendirector/server.json'))
    if (
      d?.mode === 'desktop' &&
      d.version === 1 &&
      livePid(d.pid) &&
      realpathSync.native(d.workspace) === realpathSync.native(workspace)
    )
      return { kind: 'desktop', url: address(d.url), workspace: d.workspace }
  } catch {}
}
async function probe(target, includeUpdates = false) {
  if (!target) return null
  try {
    const get = async (path) => {
      const r = await fetch(address(target.url, target.kind === 'remote') + path, {
        redirect: 'error',
        signal: AbortSignal.timeout(3500),
        headers: { 'X-OpenDirector-Request': '1' },
      })
      if (!r.ok) throw Error('offline')
      return r.json()
    }
    const [health, metadata] = await Promise.all([
      get('/api/health'),
      get(target.kind === 'desktop' ? '/api/updates' : '/openapi.json'),
    ])
    if (health.status !== 'ok') return null
    if (target.kind === 'desktop') {
      if (metadata.installation !== 'desktop' || !metadata.current) return null
      const desktop = { ...target, version: metadata.current }
      if (includeUpdates && metadata.platform && metadata.platform === hostPlatform()) {
        Object.assign(desktop, runningOffer(metadata, downloadPolicy(config)))
        desktop.platform = metadata.platform
      }
      return desktop
    }
    if (!metadata.info?.title?.includes('OpenDirector') || !metadata.info.version) return null
    return { ...target, version: metadata.info.version }
  } catch {
    return null
  }
}
export async function boundTarget(saved, desktop, local) {
  if (saved?.kind === 'local') return local === undefined ? localRecord() : local
  if (saved?.kind !== 'desktop') return saved
  return desktop?.workspace === saved.workspace ? desktop : null
}
const binding = () => read(join(root, 'connection.json'))
function validatedLocal(record) {
  try {
    if (!record) return undefined
    const { pid, port, url, workspace: path } = record
    if (
      !Number.isSafeInteger(pid) ||
      pid <= 1 ||
      !Number.isInteger(port) ||
      port < 1 ||
      port > 65535 ||
      url !== 'http://127.0.0.1:' + port ||
      !path ||
      realpathSync.native(path) !== realpathSync.native(workspace)
    )
      return undefined
    if (!livePid(pid)) return undefined
    return { kind: 'local', url, port, pid, workspace: path }
  } catch {
    return undefined
  }
}
function publishedLocal() {
  try {
    const entry = read(join(workspace, '.opendirector/server.json'))
    if (entry?.mode === 'api' && entry.version === 1) return validatedLocal(entry)
  } catch {}
}

async function localRecord() {
  const published = publishedLocal()
  if (published) return published
  const owner = read(join(root, 'owner.json'))
  if (owner?.kind !== 'local') return
  const record = validatedLocal(owner)
  if (!record) return
  try {
    await verifyLocalProcess(record)
  } catch {
    return
  }
  return publishedLocal() ?? (owned(record) ? record : undefined)
}

function owned(record) {
  if (!record) return false
  const owner = read(join(root, 'owner.json'))
  return owner?.pid === record.pid && owner.url === record.url && owner.workspace === record.workspace
}
async function existingService() {
  const record = await localRecord()
  const target = await probe(record || discover())
  if (target) return target
  const pid = record?.pid ?? read(join(workspace, '.opendirector/server.json'))?.pid
  if (livePid(pid)) throw Error('offline')
}
let downloadProgress
function desktopProgress(value, progress) {
  phase = value
  downloadProgress = progress
}
let localError
let phase = '',
  active = ''
const journal = join(root, 'operations')
const lifecycle = join(home, '.opendirector', '.opendirector', 'dsh-lifecycle')
const info = (t) => t && { kind: t.kind, url: t.url, version: t.version }
export async function status(refresh = false) {
  const before = operationState(journal)
  const saved = binding()
  const desktop = discover()
  const detected = probe(desktop, true)
  const record = await localRecord()
  const target = await boundTarget(saved, desktop, record ?? null)
  const local = probe(record)
  const [connected, available, healthy] = await Promise.all([
    target?.kind === 'local' ? local : target && target === desktop ? detected : probe(target),
    detected,
    local,
  ])
  const [controls, running] = await Promise.all([
    active ? null : desktopState(available || desktop),
    owned(record) ? localPower(record, healthy) : null,
  ])
  const control = controls?.desktopControl
  if (control?.state === 'running') {
    control.unhealthy = !available
    control.external = !desktopOwned(control)
    if (control.external) controls.desktopCanUpgrade = false
  }
  const offer = control?.state === 'stopped' ? await stoppedOffer(downloadPolicy(config), refresh) : undefined
  if (offer?.update && offer.id === control.id) controls.desktopCanUpgrade = true
  const after = operationState(journal)
  if (before.revision !== after.revision || before.active !== after.active) return status()
  const installed = existsSync(binary())
  const version = installed && !active ? installedVersion(runtimeRoot()) : undefined
  return {
    revision: before.revision,
    pluginVersion,
    interrupted: before.interrupted,
    autoConnect: !before.interrupted && !before.installFailed && saved !== null,
    workspaceOwner: record ? 'local' : desktop ? 'desktop' : undefined,
    desktopStoppedOffer: offer,
    bound: info(saved),
    connected: info(connected),
    desktop: info(available),
    ...(!active && controls),
    remoteUrl: saved?.kind === 'remote' ? saved.url : read(join(root, 'remote.json'))?.url,
    desktopUpdate: available?.update,
    desktopInstaller:
      available?.installer &&
      installerSources(available.update, available.platform, downloadPolicy(config))[0],
    managedTools: Boolean(hostPlatform()),
    desktopManualQuit: Boolean(controls?.desktopCanUpgrade && process.platform === 'win32'),
    installed,
    uninstallId: installed && !active && !record && version ? runtimeId(runtimeRoot(), version) : undefined,
    installingVersion: before.installation?.version ?? installingVersion,
    installation: before.installation,
    install: !installed && !active && !healthy && !available ? preview(null, refresh) : undefined,
    shared: !running ? info(healthy) : undefined,
    localError: healthy ? undefined : localError || (before.installFailed ? 'installFailed' : undefined),
    local: installed && !active ? localUpdates(version, refresh) : undefined,
    running,
    phase: before.installation?.phase ?? phase,
    downloadProgress: active === 'desktop' && phase === 'desktopDownload' ? downloadProgress : undefined,
    active: before.active === 'install' ? 'local' : active || before.active || '',
  }
}
async function checkPort(port) {
  const server = createServer()
  await new Promise((resolve, reject) => server.once('error', reject).listen(port, '127.0.0.1', resolve))
  await new Promise((resolve) => server.close(resolve))
}

export async function freePort(check = checkPort) {
  for (let port = 18000; port <= 65535; port++) {
    try {
      await check(port)
      return port
    } catch (e) {
      if (e.code !== 'EADDRINUSE') throw e
    }
  }
  throw Error('startFailed')
}

const launchctl = (...args) => run('/bin/launchctl', args, { timeout: 10000 })
function serviceId() {
  const id = createHash('sha256')
    .update(realpathSync(root))
    .update('\0')
    .update(workspace)
    .digest('hex')
    .slice(0, 16)
  return 'app.opendirector.dsh.' + id
}

async function unloadIdleService(retries = 0) {
  if (process.platform === 'win32') return
  const service = 'gui/' + process.getuid() + '/' + serviceId()
  let stdout
  try {
    stdout = (await launchctl('print', service)).stdout
  } catch (e) {
    if (e.code === 113 || e.code === 3) return
    throw e
  }
  if (!/^\s*state = (not running|exited)\s*$/m.test(stdout) || /^\s*pid = \d+/m.test(stdout)) {
    if (!retries) throw Error('startFailed')
    await delay(150)
    return unloadIdleService(retries - 1)
  }
  await launchctl('bootout', service)
}

async function launchLocal(port) {
  const path = await mediaPath()
  mkdirSync(workspace, { recursive: true, mode: 0o700 })
  if (process.platform === 'win32') {
    const childEnv = uvEnvironment(path, home)
    return launchWindowsService(
      realpathSync.native(binary()),
      realpathSync.native(workspace),
      port,
      pythonEnv(childEnv),
    )
  }
  await unloadIdleService()
  const label = serviceId()
  const file = join(root, label + '.plist')
  const job = {
    Label: label,
    ProgramArguments: [binary(), 'serve', '--port', String(port)],
    WorkingDirectory: root,
    EnvironmentVariables: pythonEnv({ OPENDIRECTOR_ROOT: workspace, PATH: path }),
    RunAtLoad: true,
    KeepAlive: false,
  }
  const tmp = file + '.' + randomUUID()
  try {
    writeFileSync(tmp, JSON.stringify(job), { mode: 0o600, flag: 'wx' })
    await run('/usr/bin/plutil', ['-convert', 'xml1', tmp])
    renameSync(tmp, file)
    await launchctl('bootstrap', 'gui/' + process.getuid(), file)
  } finally {
    rmSync(tmp, { force: true })
  }
}

async function startLocal() {
  const existing = await existingService()
  if (existing) throw Error('workspaceBusy')
  if (!existsSync(binary())) throw Error('changed')
  phase = 'starting'
  try {
    const port = await freePort()
    const child = await launchLocal(port)
    for (let i = 0; i < 80; i++) {
      await delay(350)
      if (child && (child.exitCode !== null || child.signalCode)) throw Error('serviceExited')
      const target = publishedLocal()
      if (target?.url === 'http://127.0.0.1:' + port && (await probe(target))) {
        save('owner', target)
        return target
      }
    }
  } catch (error) {
    if (error.message === 'serviceExited') throw error
    throw Error('startFailed')
  }
  throw Error('startTimeout')
}
export async function localPower(record, healthy, verify = verifyLocalProcess) {
  if (!record) return null
  const { url, pid } = record
  if (healthy) return { url, pid }
  try {
    await verify(record)
    return { url, pid, unhealthy: true }
  } catch {
    return null
  }
}

async function verifyLocalProcess({ pid, port }) {
  if (process.platform === 'win32') return windowsService(realpathSync.native(binary()), { pid, port })
  const inspect = async (id, format) =>
    (await run('/bin/ps', ['-ww', '-p', String(id), '-o', format], { timeout: 2500 })).stdout.trim()
  const server = await inspect(pid, 'ppid=,command=')
  const parent = Number(server.split(/\s+/)[0])
  if (
    !Number.isSafeInteger(parent) ||
    parent <= 1 ||
    !server.includes(' -m opendirector_api.server --port ' + port + ' ')
  )
    throw Error('stopFailed')
  const launcher = await inspect(parent, 'command=')
  if (!launcher.endsWith(' ' + binary() + ' serve --port ' + port)) throw Error('stopFailed')
  const { stdout } = await run(
    '/usr/sbin/lsof',
    ['-nP', '-a', '-p', String(pid), '-iTCP:' + port, '-sTCP:LISTEN', '-Fn'],
    { timeout: 3000 },
  )
  if (!stdout.split('\n').includes('n127.0.0.1:' + port) || (await inspect(pid, 'ppid=,command=')) !== server)
    throw Error('stopFailed')
}

async function stopLocal(expected) {
  const record = await localRecord()
  if (!owned(record) || record.pid !== expected?.pid || record.url !== expected?.url) throw Error('changed')
  if (process.platform === 'win32') {
    await windowsService(realpathSync.native(binary()), record, true)
    return
  }
  await verifyLocalProcess(record)
  const { pid } = record
  process.kill(pid, 'SIGTERM')
  for (let n = 0; n < 80; n++) {
    await delay(150)
    try {
      process.kill(pid, 0)
    } catch (e) {
      if (e.code === 'ESRCH') return unloadIdleService(40)
      throw e
    }
  }
  throw Error('stopFailed')
}

async function prepareRuntime(dir, requestedVersion, progress) {
  const options = { cwd: dir, env: uvEnvironment(env.PATH, home) }
  phase = 'preparing'
  progress?.(phase)
  mkdirSync(root, { recursive: true, mode: 0o700 })
  const policy = { ...downloadPolicy(config), selections: new Map() }
  const uv = await toolCommand('uv', policy, progress)
  const dirs = []
  for (const tool of ['uv', 'ffmpeg', 'ffprobe']) {
    const command = tool === 'uv' ? uv : await toolCommand(tool, policy, progress)
    dirs.push(dirname(command))
    await run(command, [tool === 'uv' ? '--version' : '-version'], {
      env: options.env,
      windowsHide: true,
      timeout: 10000,
    }).catch(() => {
      throw Error(missingTool[tool])
    })
  }
  options.env.PATH = [...new Set(dirs), env.PATH].join(delimiter)
  phase = 'creatingRuntime'
  progress?.(phase, installingVersion)
  const source = await selectSource(policy, 'python', '/')
  const child = { ...options.env, UV_PYTHON_INSTALL_MIRROR: source }
  try {
    await run(uv, ['venv', '--no-config', '--allow-existing', '--python', '3.12', join(dir, 'runtime')], {
      ...options,
      env: child,
      timeout: 240000,
    })
  } catch (error) {
    failedSource(policy, 'python', source)
    throw error
  }
  phase = 'downloading'
  progress?.(phase, installingVersion)
  const version = requestedVersion ?? (await resolveWheel(dir, env.PATH, uv, policy, 120000))
  installingVersion = version
  progress?.(phase, version)
  const index = await selectSource(policy, 'pip', '/opendirector/')
  const mirrors = availableMirrors(policy, 'pypi')
  try {
    await run(
      layout(dir).python,
      ['-I', fileURLToPath(new URL('./install.py', import.meta.url)), version, config, uv, index, ...mirrors],
      { ...options, timeout: 600000 },
    )
  } catch (error) {
    failedSource(policy, 'pip', index)
    const prefix = error.stdout?.trim()
    if (mirrors.includes(prefix)) failedSource(policy, 'pypi', prefix)
    throw error
  }
  phase = 'checkingRuntime'
  progress?.(phase, installingVersion)
  if (installedVersion(dir) !== version) throw Error('installFailed')
  await run(layout(dir).cli, ['--help'], { ...options, env: pythonEnv(options.env), timeout: 30000 })
}

function runtimeId(dir, version) {
  return (dir === root ? 'runtime' : basename(dir)) + ':' + version
}

function assertStopped(pid) {
  if (!Number.isSafeInteger(pid) || pid <= 1) return
  try {
    process.kill(pid, 0)
  } catch (error) {
    if (error.code === 'ESRCH') return
  }
  throw Error('changed')
}

function checkRemoval(id) {
  const dir = runtimeRoot()
  const version = installedVersion(dir)
  if (!version || id !== runtimeId(dir, version) || !existsSync(layout(dir).cli) || publishedLocal())
    throw Error('changed')
  const runtime = join(dir, 'runtime')
  if (
    !lstatSync(dir).isDirectory() ||
    !lstatSync(runtime).isDirectory() ||
    !lstatSync(join(runtime, 'pyvenv.cfg')).isFile()
  )
    throw Error('uninstallFailed')
  assertStopped(read(join(root, 'owner.json'))?.pid)
  const path = realpathSync.native(runtime)
  for (const folder of new Set([workspace, join(root, 'workspace'), join(home, '.opendirector')])) {
    const target = existsSync(folder) ? realpathSync.native(folder) : resolve(folder)
    const suffix = relative(path, target)
    if (!isAbsolute(suffix) && suffix !== '..' && !suffix.startsWith('..' + sep))
      throw Error('uninstallFailed')
    if (folder === join(root, 'workspace')) {
      const record = read(join(folder, '.opendirector/server.json'))
      if (record?.mode === 'api') assertStopped(record.pid)
    }
  }
  return runtime
}

async function uninstall(id, saved) {
  await protectProjects(realpathSync.native(checkRemoval(id)), workspace)
  await unloadIdleService()
  const runtime = checkRemoval(id)
  const removed = join(root, '.uninstall-' + randomUUID())
  if (saved?.kind === 'local') save('connection', null)
  save('owner', null)
  renameSync(runtime, removed)
  localError = undefined
  await rm(removed, { recursive: true, maxRetries: 5, retryDelay: 200 })
}

async function install(progress) {
  mkdirSync(root, { recursive: true, mode: 0o700 })
  const dir = mkdtempSync(join(root, 'runtime-'))
  try {
    await prepareRuntime(dir, undefined, progress)
    save('active-runtime', basename(dir))
  } catch (error) {
    rmSync(dir, { recursive: true, force: true })
    throw error
  }
  progress?.('starting', installingVersion)
  return startLocal()
}

async function upgrade(input) {
  const previous = runtimeRoot()
  const check = async () => {
    if (runtimeRoot() !== previous || !existsSync(binary())) throw Error('changed')
    const record = await localRecord()
    if ((record && !owned(record)) || (input.running && discover())) throw Error('changed')
    verifyUpgrade(input, localUpdates(installedVersion(previous)), record)
  }
  await check()
  const dir = mkdtempSync(join(root, 'runtime-'))
  let switched = false
  let stopped = false
  try {
    await prepareRuntime(dir, input.update)
    await check()
    if (input.running) {
      phase = 'stopping'
      await stopLocal(input.running)
      stopped = true
    }
    await unloadIdleService(stopped ? 40 : 0)
    save('active-runtime', basename(dir))
    switched = true
    if (stopped) await startLocal()
  } catch (error) {
    if (switched || stopped) {
      try {
        await unloadIdleService()
        save('active-runtime', previous === root ? null : basename(previous))
        switched = false
        if (stopped) await startLocal()
      } catch {
        throw Error('recoveryFailed')
      }
    }
    throw error
  } finally {
    if (!switched) rmSync(dir, { recursive: true, force: true })
  }
}
async function firstAvailable(saved, desktop) {
  const local = await localRecord()
  const previous = await boundTarget(saved, desktop, local ?? null)
  const remote = read(join(root, 'remote.json'))
  const seen = new Set()
  for (const candidate of [
    previous,
    desktop,
    local,
    remote?.url && { kind: 'remote', url: remote.url },
  ]) {
    if (!candidate || seen.has(candidate.url)) continue
    seen.add(candidate.url)
    const checked = await probe(candidate)
    if (checked) return checked
  }
}

function desktopOwned(control) {
  return Boolean(control?.id && read(join(root, 'desktop-owner.json')) === control.id)
}

async function launchDesktop(action) {
  if (await existingService()) throw Error('workspaceBusy')
  const next = await ensureDesktop(action, downloadPolicy(config), desktopProgress, () => probe(discover()))
  const { desktopControl } = await desktopState(next)
  if (desktopControl?.state !== 'running') throw Error('desktopVerify')
  save('desktop-owner', desktopControl.id)
  return next
}

const connectionActions = new Set([
  'auto',
  'disconnect',
  'retry',
  'desktop',
  'connectLocal',
  'remote',
  'acknowledge',
])
export async function change(action, input, expected) {
  if (typeof action !== 'string' || action.length > 32) throw Error('invalid')
  if (action === 'auto' && operationState(journal).interrupted) return
  const run = () => withOperation(journal, action, expected, (progress) => perform(action, input, progress))
  return connectionActions.has(action) ? run() : withLease(lifecycle, run)
}

async function perform(action, input, progress) {
  if (action === 'acknowledge') return
  const saved = binding()
  if (
    ['upgradeDesktop', 'stopDesktop', 'restartDesktop', 'uninstallDesktop', 'adoptDesktop'].includes(action)
  ) {
    active = 'desktop'
    phase = 'checking'
    try {
      const detected = discover()
      const target = (await probe(detected, true)) || detected
      const { desktopControl: control } = await desktopState(target)
      if (!control || input?.id !== control.id) throw Error('changed')
      const running = control.state === 'running'
      if (action === 'adoptDesktop') {
        if (!running) throw Error('changed')
        save('desktop-owner', control.id)
        return
      }
      if (running && !desktopOwned(control)) throw Error('changed')
      if (action === 'upgradeDesktop') {
        if (Boolean(input.stopped) === running) throw Error('changed')
        let restored = false
        try {
          await upgradeDesktop(input, () => probe(discover(), true), desktopProgress, downloadPolicy(config))
        } catch (error) {
          if (error.message !== 'desktopRestored') throw error
          restored = true
        }
        if (running) {
          const next = await probe(discover())
          const current = next && (await desktopState(next)).desktopControl
          if (current?.state !== 'running' || next.version !== (restored ? input.version : input.update))
            throw Error('desktopUnconfirmed')
          save('desktop-owner', current.id)
          if (saved?.kind === 'desktop') save('connection', next)
        }
        if (restored) throw Error('desktopRestored')
        return
      }
      if (action === 'uninstallDesktop') {
        phase = 'uninstalling'
        await uninstallDesktop(input.id, workspace)
        if ((await desktopState(null)).desktopState !== 'uninstalled') throw Error('uninstallFailed')
      } else {
        if (!running || !target) throw Error('changed')
        phase = 'stopping'
        await stopDesktop(target, input.id)
      }
      save('desktop-owner', null)
      if (saved?.kind === 'desktop') save('connection', null)
      if (action === 'restartDesktop') {
        phase = 'desktopStarting'
        const next = await launchDesktop('startDesktop')
        if (saved?.kind === 'desktop') save('connection', next)
      }
    } catch (error) {
      const fallback = {
        stopping: 'stopFailed',
        uninstalling: 'uninstallFailed',
        desktopStarting: 'desktopStartFailed',
      }
      throw Error(
        [
          'changed',
          'workspaceBusy',
          'desktopPermission',
          'desktopVerify',
          'desktopCancelled',
          'desktopRestored',
          'desktopUnconfirmed',
          'desktopManualStop',
          'desktopStartFailed',
          'windowsUnconfirmed',
        ].includes(error.message)
          ? error.message
          : fallback[phase] || 'desktopFailed',
      )
    } finally {
      phase = ''
      active = ''
    }
    return
  }
  if (action === 'uninstall') {
    active = 'local'
    phase = 'uninstalling'
    try {
      await uninstall(input?.id, saved)
    } catch (error) {
      throw Error(error.message === 'changed' ? 'changed' : 'uninstallFailed')
    } finally {
      active = ''
      phase = ''
    }
    return
  }
  if (action === 'upgrade') {
    active = 'local'
    phase = 'preparing'
    try {
      await upgrade(input)
    } catch (error) {
      throw Error(
        [
          'changed',
          'mediaSetupFailed',
          'uvSetupFailed',
          'missingUv',
          'missingFfmpeg',
          'missingFfprobe',
          'recoveryFailed',
          'stopFailed',
        ].includes(error.message)
          ? error.message
          : 'upgradeFailed',
      )
    } finally {
      installingVersion = undefined
      active = ''
      phase = ''
    }
    return
  }
  if (action === 'stop' || action === 'restart') {
    active = 'local'
    phase = 'stopping'
    try {
      await stopLocal(input)
      save('owner', null)
      if (saved?.kind === 'local') save('connection', null)
      if (action === 'restart') {
        const next = await startLocal()
        if (saved?.kind === 'local') save('connection', next)
      }
    } catch (e) {
      throw Error(
        ['changed', 'workspaceBusy', 'startFailed', 'startTimeout', 'serviceExited'].includes(e.message)
          ? e.message
          : 'stopFailed',
      )
    } finally {
      active = ''
      phase = ''
    }
    return
  }
  if (action === 'disconnect') {
    if (saved?.kind === 'remote') save('remote', { url: saved.url })
    save('connection', null)
    phase = ''
    return
  }
  if (action === 'auto' && saved === null) return
  if (action === 'install' && existsSync(binary())) throw Error('changed')
  const desktop = discover()
  if (action === 'desktop' && (!desktop || desktop.url !== input)) throw Error('changed')
  if (action === 'remote') input = address(input, true)
  const openingDesktop = ['startDesktop', 'installDesktop'].includes(action)
  if (
    !openingDesktop &&
    !['auto', 'install', 'connectLocal', 'local', 'desktop', 'remote', 'retry'].includes(action)
  )
    throw Error('invalid')
  if (action === 'retry' && !saved) throw Error('changed')
  const localAction = ['install', 'local'].includes(action)
  if (localAction) localError = undefined
  active = openingDesktop ? 'desktop' : localAction ? 'local' : action === 'retry' ? saved?.kind : action
  phase = 'checking'
  try {
    let target
    switch (action) {
      case 'auto':
        break
      case 'installDesktop':
      case 'startDesktop':
        target = await launchDesktop(action)
        break
      case 'connectLocal':
        target = await localRecord()
        if (!target || target.url !== input) throw Error('changed')
        break
      case 'desktop':
        target = desktop
        break
      case 'remote':
        target = { url: input, kind: 'remote' }
        break
      case 'retry':
        target = await boundTarget(saved, desktop)
        break
      case 'local':
        target = await startLocal()
        break
      case 'install':
        if (await existingService()) throw Error('workspaceBusy')
        target = await install(progress)
        break
      default:
        throw Error('invalid')
    }
    const checked =
      action === 'auto' ? await firstAvailable(saved, desktop) : openingDesktop ? target : await probe(target)
    if (
      action === 'auto' &&
      (!checked ||
        (checked.kind === saved?.kind && checked.url === saved.url && checked.workspace === saved.workspace))
    ) {
      phase = ''
      return
    }
    if (!checked) throw Error('offline')
    if (action === 'remote' || saved?.kind === 'remote')
      save('remote', { url: action === 'remote' ? checked.url : saved.url })
    save('connection', checked)
    phase = ''
  } catch (e) {
    phase = [
      'workspaceBusy',
      'desktopPermission',
      'desktopVerify',
      'desktopInstallFailed',
      'desktopStartFailed',
      'changed',
      'offline',
      'startFailed',
      'serviceExited',
      'startTimeout',
      'mediaSetupFailed',
      'uvSetupFailed',
      'missingUv',
      'missingFfmpeg',
      'missingFfprobe',
    ].includes(e.message)
      ? e.message
      : action === 'install'
        ? {
            creatingRuntime: 'runtimeFailed',
            downloading: 'downloadFailed',
            checkingRuntime: 'runtimeInvalid',
          }[phase] || 'installFailed'
        : 'offline'
    if (localAction) localError = phase
    throw Error(phase)
  } finally {
    installingVersion = undefined
    active = ''
  }
}

export async function connectionInfo(query, signal) {
  const before = operationState(journal)
  const t = await probe(await boundTarget(binding(), discover()))
  if (!t) return { status: 'not_connected' }
  const native = t.kind === 'desktop' ? await desktopCli(t) : undefined
  const installed =
    t.kind !== 'desktop' && existsSync(binary()) && installedVersion(runtimeRoot()) === t.version && binary()
  const cli =
    t.kind === 'desktop'
      ? native?.cli
      : installed ||
        env.PATH.split(delimiter)
          .filter(Boolean)
          .map((dir) => join(dir, process.platform === 'win32' ? 'opendirector.exe' : 'opendirector'))
          .find((path) => existsSync(path))
  if (!cli) return { status: 'cli_missing' }
  const invoke = (args) =>
    run(native?.executable || cli, [...(native?.args || []), ...args], {
      env: pythonEnv({ ...env, ...native?.env }),
      signal,
      timeout: 15000,
      maxBuffer: 8388608,
    })
  if (!native && cli !== installed) {
    const version = await invoke(['version', '--json'])
    if (JSON.parse(version.stdout).current !== t.version) return { status: 'cli_incompatible' }
  }
  const { stdout } = await invoke(['--url', t.url, 'capabilities'])
  if (before.revision !== operationState(journal).revision) return { status: 'changed' }
  const commands = JSON.parse(stdout).commands
  const catalog = query
    ? commands.filter((c) => c.command.startsWith(query)).slice(0, 15)
    : [...new Set(commands.map((c) => c.command.split(' ')[0]))]
  return { status: 'connected', ...info(t), cli, catalog }
}

export async function searchProjects(query, signal) {
  if (typeof query !== 'string' || !query.trim()) return { status: 'invalid' }
  const target = await boundTarget(binding(), discover())
  if (!target) return { status: 'not_connected' }
  const term = query.trim().normalize('NFKC').toLowerCase()
  try {
    const rows = await readProjects(target, signal)
    const projects = rows.filter(
      (p) => p.name.normalize('NFKC').toLowerCase().includes(term) || p.id.toLowerCase().includes(term),
    )
    return { status: 'connected', url: target.url, projects }
  } catch (e) {
    if (signal.aborted) throw e
    return { status: e.message === 'changed' ? 'changed' : 'offline' }
  }
}

export async function listProjects(origin, signal) {
  const target = await boundTarget(binding(), discover())
  if (!target || origin !== target.url) throw Error('changed')
  return readProjects(target, signal)
}

async function readProjects(target, signal) {
  const before = operationState(journal)
  const response = await fetch(
    address(target.url, target.kind === 'remote') + '/api/creation/projects?navigation=true',
    {
      redirect: 'error',
      signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
      headers: { 'X-OpenDirector-Request': '1' },
    },
  )
  if (!response.ok) throw Error('offline')
  const links = await projectLinks(
    (await response.json()).projects,
    target.kind === 'remote' ? null : target.workspace,
  )
  if (before.revision !== operationState(journal).revision) throw Error('changed')
  return links
}
