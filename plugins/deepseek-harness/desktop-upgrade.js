import { connect } from 'node:net'
import { openMacDesktop, launchWindows } from './desktop-launch.js'
import { failedSource, selectSource } from './sources.js'
import { desktopOffer, desktopInstaller, hostPlatform, installerSources, localChecker } from './updates.js'
import { homedir, tmpdir } from 'node:os'
import {
  defaultWindowsExe,
  registeredWindowsInstall,
  windowsOwner,
  windowsRunning,
  uninstallWindows,
  startWindows,
  installWindows,
  upgradeWindows,
  upgradeStoppedWindows,
} from './windows-upgrade.js'
import { execFile } from 'node:child_process'
import { createHash } from 'node:crypto'
import { constants, createReadStream, statSync } from 'node:fs'
import { lstat, mkdir, mkdtemp, open, readFile, realpath, rm } from 'node:fs/promises'
import { basename, dirname, isAbsolute, join, resolve, sep } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { promisify } from 'node:util'

const exec = promisify(execFile)
const app = '/Applications/OpenDirector.app'
const bundle = 'org.opendirector.desktop'
const run = async (tool, args, timeout = 15000) =>
  (await exec('/usr/bin/' + tool, args, { timeout })).stdout.trim()

export async function verifyImage(image, checksum) {
  const hash = createHash('sha256')
  for await (const bytes of createReadStream(image)) hash.update(bytes)
  if (checksum.trim() !== hash.digest('hex') + '  ' + basename(image)) throw Error('desktopVerify')
}

const curl =
  process.platform === 'win32' ? join(process.env.SystemRoot, 'System32/curl.exe') : '/usr/bin/curl'

export function transferProgress(headers, bytes) {
  const response = headers.split(/^HTTP\/[\d.]+ /m).at(-1)
  const total = Number(response.match(/^content-length:\s*(\d+)\s*$/im)?.[1])
  return Number.isSafeInteger(total) && total > 0 && bytes <= total ? { bytes, total } : { bytes }
}

export async function download(url, file, limit, report) {
  if (report) await rm(file, { force: true })
  const transfer = exec(
    curl,
    [
      '-q',
      '--fail',
      '--silent',
      '--location',
      '--max-redirs',
      '4',
      '--proto',
      '=https',
      '--proto-redir',
      '=https',
      '--max-filesize',
      String(limit),
      '--connect-timeout',
      '15',
      '--max-time',
      '600',
      ...(report ? ['--dump-header', '-'] : []),
      '--output',
      file,
      url,
    ],
    { timeout: 610000 },
  )
  if (!report) return transfer
  let headers = ''
  transfer.child.stdout.on('data', (chunk) => {
    headers += chunk
  })
  const sample = () => {
    let bytes
    try {
      bytes = statSync(file).size
    } catch {
      return
    }
    if (bytes != null) report(transferProgress(headers, bytes))
  }
  const timer = setInterval(sample, 400)
  try {
    await transfer
    sample()
  } finally {
    clearInterval(timer)
  }
}

const releases = 'ThinkFlowLab/OpenDirector/releases/'
const official = 'https://github.com/' + releases
const atomgit = 'https://atomgit.com/Allen23333/OpenDirector/releases/'

function releasePolicy(policy) {
  const source = policy?.sources.github
  const mirrors = (source?.mirrors ?? []).map((base) => base + releases)
  if (policy?.atomgit) mirrors.unshift(atomgit)
  return { ...policy, sources: { desktop: { official, mirrors } } }
}

export async function fetchInstaller(dir, version, platform, policy, progress, get = download, measure) {
  const urls = installerSources(version, platform, policy)
  if (!urls.length) throw Error('changed')
  const suffix = urls.at(-1).slice(official.length)
  const file = join(dir, basename(suffix))
  const sources = releasePolicy(policy)
  const base = await selectSource(sources, 'desktop', suffix + '.sha256', measure)
  const publisher = base === atomgit ? atomgit : official
  progress('desktopDownload')
  try {
    await get(publisher + suffix + '.sha256', file + '.sha256', 1024)
    await get(base + suffix, file, 2 ** 31, (data) => progress('desktopDownload', data))
    progress('desktopVerifyProgress')
    await verifyImage(file, await readFile(file + '.sha256', 'utf8'))
    return file
  } catch (error) {
    failedSource(sources, 'desktop', base)
    throw error
  }
}

export async function inspectBundle(path, version) {
  if (!(await lstat(path)).isDirectory() || (await realpath(path)) !== path) throw Error('desktopVerify')
  const plist = join(path, 'Contents/Info.plist')
  for (const [key, expected] of Object.entries({
    CFBundleShortVersionString: version,
    CFBundleIdentifier: bundle,
    CFBundleExecutable: 'OpenDirector',
  })) {
    if (key === 'CFBundleShortVersionString' && version === undefined) continue
    if ((await run('plutil', ['-extract', key, 'raw', '-o', '-', plist])) !== expected)
      throw Error('desktopVerify')
  }
}

export async function stageImage(image, dir, version) {
  const mount = join(dir, 'mount')
  const staged = join(dir, 'OpenDirector.app')
  await mkdir(mount)
  await run(
    'hdiutil',
    ['attach', image, '-readonly', '-nobrowse', '-noautoopen', '-mountpoint', mount],
    120000,
  )
  try {
    const source = join(mount, 'OpenDirector.app')
    await inspectBundle(source, version)
    await run('ditto', [source, staged], 180000)
  } finally {
    await run('hdiutil', ['detach', mount], 30000)
  }
  await inspectBundle(staged, version)
  await run('codesign', ['--verify', '--deep', '--strict', staged], 120000)
  return staged
}

const jxa = (script, ...args) => run('osascript', ['-l', 'JavaScript', '-e', script, ...args])
const RENAME_EXCL = 4
export const swapBundles = (left, right) => moveBundle(left, right, 2)
async function moveBundle(left, right, flags) {
  await jxa(
    `ObjC.bindFunction('renamex_np', ['int', ['char *', 'char *', 'int']])
    function run(args) {
      if ($.renamex_np(args[0], args[1], +args[2]) !== 0) throw Error('swap')
    }`,
    left,
    right,
    String(flags),
  )
}

export async function runningApp(path, id, quitPid = 0) {
  const result = await jxa(
    `ObjC.import('AppKit')
    function run(args) {
      const apps = ObjC.unwrap($.NSRunningApplication.runningApplicationsWithBundleIdentifier(args[1]))
      if (!apps.length) return '0'
      const item = apps[0]
      if (apps.length !== 1 || ObjC.unwrap(item.bundleURL.path) !== args[0]) throw Error('changed')
      const pid = item.processIdentifier
      if (+args[2] && (+args[2] !== pid || !item.terminate)) throw Error('quit')
      return String(pid)
    }`,
    path,
    id,
    String(quitPid),
  )
  if (!/^\d+$/.test(result)) throw Error('changed')
  return Number(result)
}

async function macOwner(target, path = app) {
  const pid = await runningApp(path, bundle)
  const {
    pid: child,
    url,
    mode,
  } = JSON.parse(await readFile(join(target.workspace, '.opendirector/server.json'), 'utf8'))
  if (mode !== 'desktop' || !pid || !Number.isSafeInteger(child) || child <= 1 || url !== target.url)
    throw Error('changed')
  const { stdout } = await exec('/bin/ps', ['-ww', '-p', String(child), '-o', 'ppid=,command='], {
    timeout: 5000,
  })
  if (!stdout.trim().startsWith(pid + ' ') || !/ -m opendirector_api\.desktop( |$)/.test(stdout.trim()))
    throw Error('changed')
  const port = new URL(url).port
  const listeners = await exec(
    '/usr/sbin/lsof',
    ['-nP', '-a', '-p', String(child), '-iTCP:' + port, '-sTCP:LISTEN', '-Fn'],
    { timeout: 5000 },
  )
  if (!listeners.stdout.split('\n').includes('n127.0.0.1:' + port)) throw Error('changed')
  const started = await exec('/bin/ps', ['-p', pid + ',' + child, '-o', 'pid=,lstart='], { timeout: 5000 })
  if (started.stdout.trim().split('\n').length !== 2) throw Error('changed')
  return { pid, child, started: started.stdout }
}

async function fileIdentity(path, directory = false) {
  const stat = await lstat(path, { bigint: true })
  if (!(directory ? stat.isDirectory() : stat.isFile()) || (await realpath(path)) !== path)
    throw Error('changed')
  return [stat.dev, stat.ino, stat.size, stat.ctimeNs].map(String)
}

const windows = process.platform === 'win32'

async function nativeDesktop(target) {
  if (!hostPlatform()) return null
  const install = await installedDesktop()
  if (!install) return undefined
  const { exe } = install
  let owner, files
  if (windows) {
    if (!install.uninstaller || !install.version) return null
    files = await Promise.all([fileIdentity(exe), fileIdentity(install.uninstaller)])
    if (target) {
      owner = await windowsOwner({ ...target, version: install.version })
      if (
        owner.exe.toLowerCase() !== exe.toLowerCase() ||
        (target.version && install.version !== target.version)
      )
        return null
    } else if (await windowsRunning(exe)) return null
  } else {
    await inspectBundle(exe, target?.version)
    install.version =
      target?.version ??
      (await run('plutil', [
        '-extract',
        'CFBundleShortVersionString',
        'raw',
        '-o',
        '-',
        join(exe, 'Contents/Info.plist'),
      ]))
    files = await Promise.all([
      fileIdentity(exe, true),
      fileIdentity(join(exe, 'Contents/MacOS/OpenDirector')),
      fileIdentity(join(exe, 'Contents/Info.plist')),
    ])
    if (target) owner = await macOwner(target, exe)
    else {
      if (await runningApp(exe, bundle)) return null
      const processes = await exec('/bin/ps', ['-axww', '-o', 'comm='], { timeout: 5000 })
      if (processes.stdout.split('\n').some((path) => path.startsWith(exe + '/'))) return null
    }
  }
  const installId = createHash('sha256')
    .update(JSON.stringify([install, files]))
    .digest('hex')
  const id = createHash('sha256')
    .update(JSON.stringify([installId, owner, target?.workspace, target?.url]))
    .digest('hex')
  return { state: owner ? 'running' : 'stopped', id, installId, install, owner }
}

export async function desktopCli(target) {
  const snapshot = await nativeDesktop(target).catch(() => null)
  if (!snapshot?.owner) return
  const { exe, version } = snapshot.install
  const runtime = windows ? join(dirname(exe), 'resources/runtime') : join(exe, 'Contents/Resources/runtime')
  try {
    const cli = join(runtime, 'bin', windows ? 'opendirector.cmd' : 'opendirector')
    await fileIdentity(cli)
    const manifest = JSON.parse(await readFile(join(runtime, 'manifest.json'), 'utf8'))
    if (
      manifest.application !== version ||
      manifest.platform !== process.platform ||
      manifest.arch !== process.arch
    )
      return
    if (!windows) return { cli, executable: cli, args: [] }
    const executable = resolve(runtime, manifest.python)
    if (!executable.startsWith(join(runtime, 'python') + sep) || basename(executable) !== 'python.exe') return
    await fileIdentity(executable)
    return {
      cli,
      executable,
      args: ['-I', '-B', '-X', 'utf8', '-m', 'opendirector.cli'],
      env: { OPENDIRECTOR_DESKTOP_EXECUTABLE: exe },
    }
  } catch {
    return
  }
}

export async function desktopState(target, inspect = nativeDesktop) {
  const snapshot = await inspect(target).catch(() => null)
  const state = target
    ? 'found'
    : snapshot
      ? 'desktopStopped'
      : snapshot === undefined
        ? 'uninstalled'
        : 'missing'
  return {
    desktopState: state,
    desktopControl: snapshot
      ? {
          state: snapshot.state,
          id: snapshot.id,
          installId: snapshot.installId,
          version: snapshot.install.version,
        }
      : null,
    desktopCanUpgrade: Boolean(target?.installer && snapshot?.state === 'running'),
  }
}

function alive(pid) {
  try {
    process.kill(pid, 0)
    return true
  } catch (error) {
    if (error.code === 'ESRCH') return false
    throw error
  }
}

function listening(url) {
  return new Promise((resolve, reject) => {
    const socket = connect({ host: '127.0.0.1', port: Number(new URL(url).port) })
    socket.setTimeout(1000, () => socket.destroy(Error('timeout')))
    socket.once('error', (error) => (error.code === 'ECONNREFUSED' ? resolve(false) : reject(error)))
    socket.once('connect', () => {
      socket.destroy()
      resolve(true)
    })
  })
}

async function requestQuit({ install, owner }) {
  if (windows) return launchWindows(install.exe, undefined, owner)
  await runningApp(install.exe, bundle, owner.pid)
}

export async function stopDesktop(
  target,
  id,
  ops = { nativeDesktop, requestQuit, alive, listening, delay, windows },
) {
  const snapshot = await ops.nativeDesktop(target).catch(() => null)
  if (!snapshot?.owner || snapshot.id !== id) throw Error('changed')
  const { pid, child } = snapshot.owner
  try {
    await ops.requestQuit(snapshot)
    const deadline = Date.now() + 60000
    while (Date.now() < deadline) {
      if (!ops.alive(pid) && !ops.alive(child) && !(await ops.listening(target.url))) return
      await ops.delay(500)
    }
    if (ops.alive(pid)) throw Error(ops.windows ? 'desktopManualStop' : 'desktopCancelled')
  } catch (error) {
    if (['desktopManualStop', 'desktopCancelled', 'changed'].includes(error.message)) throw error
  }
  throw Error('stopFailed')
}

function desktopData() {
  if (process.env.OPENDIRECTOR_DESKTOP_DATA) return resolve(process.env.OPENDIRECTOR_DESKTOP_DATA)
  const parent = windows ? process.env.APPDATA : join(homedir(), 'Library', 'Application Support')
  if (!parent) throw Error('changed')
  return join(parent, 'OpenDirector')
}

async function savedProjectHome(file) {
  const handle = await open(file, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK).catch(
    async (error) => {
      if (error.code !== 'ENOENT') throw error
      const entry = await lstat(file).catch((missing) => {
        if (missing.code !== 'ENOENT') throw missing
      })
      if (entry) throw Error('changed')
    },
  )
  if (!handle) return
  try {
    const stat = await handle.stat({ bigint: true })
    if (!stat.isFile() || stat.size > 256n * 1024n) throw Error('changed')
    const saved = JSON.parse(await handle.readFile('utf8'))
    const entry = await lstat(file, { bigint: true })
    if (!entry.isFile() || entry.dev !== stat.dev || entry.ino !== stat.ino || entry.ctimeNs !== stat.ctimeNs)
      throw Error('changed')
    if (saved === null) return
    const home = typeof saved === 'string' ? saved : saved?.initialize
    if (!isAbsolute(home) || !(await lstat(await realpath(home))).isDirectory()) throw Error('changed')
    return home
  } finally {
    await handle.close()
  }
}

export async function protectProjects(root, workspace, data = desktopData()) {
  const file = join(data, 'project-location.json')
  const paths = [
    workspace,
    data,
    join(homedir(), '.opendirector'),
    process.env.OPENDIRECTOR_PROJECT_HOME,
    process.env.OPENDIRECTOR_LOCAL_MODELS_ROOT,
  ].filter(Boolean)
  try {
    const home = await savedProjectHome(file)
    if (home) paths.push(home)
    const prefix = (resolve(root) + sep).toLowerCase()
    for (const path of paths) {
      const actual = await realpath(path).catch((error) => {
        if (error.code !== 'ENOENT') throw error
        return resolve(path)
      })
      if ([resolve(path), actual].some((value) => (value + sep).toLowerCase().startsWith(prefix)))
        throw Error('changed')
    }
  } catch {
    throw Error('changed')
  }
}

export async function uninstallDesktop(id, workspace, ops = { nativeDesktop, removeDesktop }) {
  const snapshot = await ops.nativeDesktop().catch(() => null)
  if (snapshot?.state !== 'stopped' || snapshot.id !== id || !workspace) throw Error('changed')
  const { exe } = snapshot.install
  const root = windows ? dirname(exe) : exe
  await protectProjects(root, workspace, ops.userData)
  return ops.removeDesktop(snapshot.install)
}

async function removeDesktop(install) {
  if (windows) return uninstallWindows(install)
  await jxa(
    `ObjC.import('Foundation')
    function run(args) {
      ObjC.import('AppKit')
      if (ObjC.unwrap($.NSRunningApplication.runningApplicationsWithBundleIdentifier(args[1])).length) throw Error('changed')
      if (!$.NSFileManager.defaultManager.trashItemAtURLResultingItemURLError($.NSURL.fileURLWithPath(args[0]), null, null))
        throw Error('uninstallFailed')
    }`,
    install.exe,
    bundle,
  )
}

let offers
function checkLatest(policy, version, refresh = false) {
  const key = JSON.stringify(policy)
  if (offers?.key !== key)
    offers = { key, check: localChecker(() => latestDesktopVersion(hostPlatform(), exec, policy)) }
  return offers.check(version, refresh)
}

export function runningOffer(metadata, policy, check = checkLatest) {
  const published = { update: desktopOffer(metadata), installer: desktopInstaller(metadata) }
  if (
    published.update ||
    metadata.automatic === false ||
    metadata.checking ||
    !(metadata.status === 'idle' || ['timeout', 'network', 'server', 'limited'].includes(metadata.error))
  )
    return published
  const { update } = check(policy, metadata.current)
  if (!update || metadata.skipped === update) return published
  return { update, installer: installerSources(update, metadata.platform)[0] }
}

export async function stoppedOffer(policy, refresh = false) {
  const snapshot = await nativeDesktop().catch(() => null)
  if (snapshot?.state !== 'stopped') return
  const { version } = snapshot.install
  const platform = hostPlatform()
  const { update, checking } = checkLatest(policy, version, refresh)
  return {
    id: snapshot.id,
    version,
    update,
    checking,
    platform,
    installer: installerSources(update, platform)[0],
    stopped: true,
  }
}

export async function upgradeDesktop(input, current, progress, policy) {
  const stopped = input?.stopped === true
  const inspect = stopped ? () => stoppedOffer(policy) : current
  const target = await inspect()
  if (
    !target?.installer ||
    !input ||
    target.platform !== hostPlatform() ||
    target.installer !== installerSources(target.update, target.platform)[0] ||
    (stopped && target.id !== input.id) ||
    target.url !== input?.url ||
    target.version !== input.version ||
    target.update !== input.update
  )
    throw Error('changed')
  const prepare = (dir, version) => fetchInstaller(dir, version, target.platform, policy, progress)
  const control = await nativeDesktop(stopped ? null : target)
  if (!control || control.id !== input.id) throw Error('changed')
  await protectProjects(windows ? dirname(control.install.exe) : control.install.exe, target.workspace)
  if (windows)
    return stopped
      ? upgradeStoppedWindows(target, control.install.exe, nativeDesktop, progress, prepare)
      : upgradeWindows(target, current, progress, prepare, undefined, control.owner)
  const app = control.install.exe
  await inspectBundle(app, target.version)
  const original = await lstat(app)
  const dir = await mkdtemp(join(dirname(app), '.opendirector-update-')).catch(() => {
    throw Error('desktopPermission')
  })
  let keep = false
  let quit = false
  const open = () => startDesktop(app)
  async function confirm(version) {
    if (stopped) {
      const next = await nativeDesktop()
      return next?.state === 'stopped' && next.install.exe === app && next.install.version === version
    }
    await open()
    const deadline = Date.now() + 90000
    while (Date.now() < deadline) {
      await delay(1000)
      const next = await current()
      if (next?.workspace === target.workspace && next.version === version && (await macOwner(next, app)))
        return true
    }
    return false
  }
  try {
    const image = await prepare(dir, target.update)
    const staged = await stageImage(image, dir, target.update)
    const fresh = await inspect()
    if (
      fresh?.installer !== target.installer ||
      (stopped && fresh.id !== target.id) ||
      fresh.workspace !== target.workspace ||
      fresh.version !== target.version ||
      fresh.url !== target.url
    )
      throw Error('changed')
    if (!stopped) {
      progress('desktopQuit')
      await stopDesktop(target, control.id)
      quit = true
    }
    await inspectBundle(app, target.version)
    const atQuit = await lstat(app)
    if (original.dev !== atQuit.dev || original.ino !== atQuit.ino || (await runningApp(app, bundle))) {
      quit = false
      throw Error('changed')
    }
    progress(stopped ? 'desktopInstalling' : 'desktopRestart')
    await swapBundles(app, staged)
    keep = true
    quit = false
    if (await confirm(target.update).catch(() => false)) {
      keep = false
      return
    }
    if (await runningApp(app, bundle)) throw Error('desktopUnconfirmed')
    await inspectBundle(staged, target.version)
    await inspectBundle(app, target.update)
    await swapBundles(app, staged)
    keep = false
    if (!(await confirm(target.version).catch(() => false))) throw Error('desktopUnconfirmed')
    throw Error('desktopRestored')
  } finally {
    if (quit) await open().catch(() => {})
    if (!keep) await cleanupStage(dir)
  }
}

async function cleanupStage(dir) {
  const mount = await lstat(join(dir, 'mount')).catch(() => null)
  if (!mount || mount.dev === (await lstat(dir)).dev)
    await rm(dir, { recursive: true, force: true }).catch(() => {})
}

async function installedDesktop() {
  const paths =
    process.platform === 'win32'
      ? [defaultWindowsExe()]
      : [app, join(homedir(), 'Applications/OpenDirector.app')]
  let found
  for (const path of paths) {
    try {
      const item = await lstat(path)
      if (found || !(windows ? item.isFile() : item.isDirectory())) throw Error('desktopVerify')
      found = { exe: path }
    } catch (error) {
      if (error.code !== 'ENOENT') throw error
    }
  }
  if (!windows) return found
  const registered = await registeredWindowsInstall()
  if (found && registered?.exe.toLowerCase() !== found.exe.toLowerCase()) throw Error('changed')
  return registered
}

export async function latestDesktopVersion(platform, request = exec, policy, measure) {
  const sources = releasePolicy(policy)
  delete sources.selections
  const desktop = sources.sources.desktop
  for (;;) {
    const base = await selectSource(sources, 'desktop', 'latest', measure)
    try {
      return await releaseVersion(base, platform, request)
    } catch (error) {
      if (base === official) throw error
      desktop.mirrors = desktop.mirrors.filter((url) => url !== base)
    }
  }
}

async function releaseVersion(base, platform, request) {
  const { stdout } = await request(
    curl,
    ['-q', '--fail', '--silent', '--head', '--retry', '2', '--max-time', '12', base + 'latest'],
    { timeout: 41000 },
  )
  const headers = stdout
    .trimEnd()
    .split(/\r?\n\r?\n/)
    .at(-1)
  const locations = [...headers.matchAll(/^location:[ \t]*([^\r\n]*)/gim)]
  if (!/^HTTP\/[\d.]+ (301|302|303|307|308)\b/.test(headers) || locations.length !== 1)
    throw Error('desktopVerify')
  const target = locations[0][1].trim()
  let location
  try {
    location = new URL(target, base + 'latest').href
  } catch {
    throw Error('desktopVerify')
  }
  const prefix = [base, official].map((url) => url + 'tag/v').find((prefix) => location.startsWith(prefix))
  const version = prefix && location.slice(prefix.length)
  if (!installerSources(version, platform).length) throw Error('desktopVerify')
  return version
}

async function installDesktop(policy, progress) {
  const platform = hostPlatform()
  if (!platform) throw Error('changed')
  const windows = process.platform === 'win32'
  const dir = await mkdtemp(join(windows ? tmpdir() : dirname(app), '.opendirector-install-')).catch(() => {
    throw Error(windows ? 'desktopInstallFailed' : 'desktopPermission')
  })
  try {
    progress('desktopDownload')
    policy = { ...policy, selections: new Map() }
    const version = await latestDesktopVersion(platform, exec, policy)
    const file = await fetchInstaller(dir, version, platform, policy, progress)
    progress('desktopInstalling')
    if (await installedDesktop()) throw Error('changed')
    if (windows) return await installWindows(file)
    const staged = await stageImage(file, dir, version)
    await moveBundle(staged, app, RENAME_EXCL)
  } finally {
    await cleanupStage(dir)
  }
}

async function startDesktop(path) {
  if (process.platform === 'win32') return startWindows(path)
  await inspectBundle(path)
  if (!(await runningApp(path, bundle))) await openMacDesktop(path)
}

export async function ensureDesktop(
  action,
  policy,
  progress,
  detect,
  ops = {
    installedDesktop: async () => (await installedDesktop())?.exe,
    installDesktop,
    startDesktop,
    delay,
    verify: nativeDesktop,
  },
) {
  const ready = await detect()
  if (ready) throw Error('changed')
  let failure = 'desktopInstallFailed'
  try {
    let path = await ops.installedDesktop()
    if (!path) {
      if (action !== 'installDesktop') throw Error('changed')
      await ops.installDesktop(policy, progress)
      path = await ops.installedDesktop()
      if (!path) throw Error(failure)
    }
    failure = 'desktopStartFailed'
    progress('desktopStarting')
    await ops.startDesktop(path)
    const deadline = Date.now() + 90000
    while (Date.now() < deadline) {
      const target = await detect()
      if (target) {
        const live = await ops.verify(target)
        if (live?.state !== 'running' || live.install.exe !== path) throw Error('changed')
        return target
      }
      await ops.delay(750)
    }
    throw Error(failure)
  } catch (error) {
    if (['desktopPermission', 'desktopVerify', 'changed'].includes(error.message)) throw error
    throw Error(failure)
  }
}
