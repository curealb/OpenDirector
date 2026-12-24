import { desktopOffer, localChecker, installedVersion, hostPlatform, installerSources } from '../updates.js'
import { downloadPolicy } from '../sources.js'
import { projectLinks } from '../projects.js'
import { randomUUID } from 'node:crypto'
import { readFile, readdir, mkdtemp, mkdir, writeFile, symlink, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import assert from 'node:assert/strict'
import { address, boundTarget } from '../runtime.js'
import { apply } from '../index.js'

test('plugin metadata and status separate the DSH plugin from Desktop and the background service', async (t) => {
  const manifest = JSON.parse(await readFile(new URL('../package.json', import.meta.url), 'utf8'))
  const zh = JSON.parse(await readFile(new URL('../locale/zh.json', import.meta.url), 'utf8'))
  const en = JSON.parse(await readFile(new URL('../locale/en.json', import.meta.url), 'utf8'))
  assert.equal(zh.meta.title, 'OpenDirector 插件')
  assert.equal(en.meta.title, 'OpenDirector plugin')
  assert.match(zh.meta.description, /DSH 插件/)
  assert.match(zh.meta.description, /不会更新桌面应用或后台服务/)
  assert.match(en.meta.description, /DSH plugin/)
  assert.match(en.meta.description, /not the Desktop app or background service/)

  const dir = await mkdtemp(join(tmpdir(), 'od-plugin-version-'))
  const previous = {
    DSH_HOME: process.env.DSH_HOME,
    OPENDIRECTOR_ROOT: process.env.OPENDIRECTOR_ROOT,
  }
  process.env.DSH_HOME = dir
  process.env.OPENDIRECTOR_ROOT = join(dir, 'workspace')
  t.after(async () => {
    for (const [key, value] of Object.entries(previous)) {
      if (value === undefined) delete process.env[key]
      else process.env[key] = value
    }
    await rm(dir, { recursive: true, force: true })
  })
  const runtime = await import('../runtime.js?plugin-version-test')
  assert.equal((await runtime.status()).pluginVersion, manifest.version)
})

test('accept HTTPS origins and loopback tunnels only', () => {
  for (const url of [
    'http://remote.test',
    'https://test:password@remote.test',
    'https://remote.test/path',
    'https://remote.test?token=x',
    'file:///tmp/x',
  ])
    assert.throws(() => address(url, true))
  assert.equal(address('http://127.0.0.1:18001'), 'http://127.0.0.1:18001')
  assert.equal(address('https://studio.example.com/', true), 'https://studio.example.com')
})
test('only follow a changed port within the previously selected desktop workspace', async () => {
  const saved = { workspace: 'one', kind: 'desktop', url: 'http://127.0.0.1:18000' }
  const fresh = { ...saved, url: 'http://127.0.0.1:18001' }
  assert.equal(await boundTarget(saved, fresh), fresh)
  assert.equal(await boundTarget(saved, { ...fresh, workspace: 'two' }), null)
  assert.equal(await boundTarget(saved, undefined), null)
  const remote = { kind: 'remote', url: 'https://example.com' }
  assert.equal(await boundTarget(remote, fresh), remote)
})
test('one generic tool and guarded mutations', async () => {
  const tools = []
  let route
  const ctx = {
    inject: (_, fn) => fn(ctx),
    tools: { register: (t) => tools.push(t) },
    effect: (f) => f(),
    connection: {
      fetch: {
        register: (r) => {
          route = r
        },
      },
    },
  }
  apply(ctx)
  assert.deepEqual(
    tools.map((t) => t.name),
    ['opendirector_connection'],
  )
  assert.equal(tools[0].parameters.properties.projectQuery.type, 'string')
  assert.deepEqual(JSON.parse(await tools[0].execute({ prefix: 'project', projectQuery: 'test' }, {})), {
    status: 'invalid',
  })
  const r = await route.fetch(new Request('http://localhost/', { method: 'POST', body: '{}' }))
  assert.equal(r.status, 403)
})

test('navigation keeps only safe links and sorts dated projects first', async () => {
  const entry = { id: randomUUID(), name: 'example', path: '/private' }
  const newer = { ...entry, id: randomUUID(), updatedAt: '2026-04-02T00:00:00Z' }
  const rows = await projectLinks([entry, { ...entry, id: '../invalid' }, newer])
  assert.deepEqual(rows, [
    { id: newer.id, name: newer.name, modified: Date.parse(newer.updatedAt) },
    { id: entry.id, name: entry.name, modified: null },
  ])
})

test('only local workspace project folders get a manifest timestamp', async (t) => {
  const root = await mkdtemp(join(tmpdir(), 'od-recent-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  const path = join(root, 'projects', 'a')
  await mkdir(path, { recursive: true })
  await writeFile(join(path, 'project.json'), '')
  const alias = join(root, 'projects', 'link')
  await symlink(path, alias)
  const p = { id: randomUUID(), name: 'example', path }
  assert.ok((await projectLinks([p], root))[0].modified > 0)
  assert.equal((await projectLinks([p]))[0].modified, null)
  assert.equal((await projectLinks([p], path))[0].modified, null)
  assert.equal((await projectLinks([{ ...p, path: alias }], root))[0].modified, null)
})

test('switch only after probing, preserve original on failure and reject stale changes', async (t) => {
  const home = await mkdtemp(join(tmpdir(), 'od-switch-'))
  const previous = process.env.DSH_HOME
  process.env.DSH_HOME = home
  t.after(() => rm(home, { recursive: true, force: true }))
  let runtime
  try {
    runtime = await import('../runtime.js?switch-test')
  } finally {
    if (previous === undefined) delete process.env.DSH_HOME
    else process.env.DSH_HOME = previous
  }
  t.mock.method(globalThis, 'fetch', async (url) => {
    if (url.includes('offline.test')) throw Error('offline')
    return Response.json(
      url.endsWith('/api/health')
        ? { status: 'ok' }
        : { info: { title: 'OpenDirector', version: '1' }, installation: 'desktop', current: '1' },
    )
  })
  await runtime.change('remote', 'https://one.test', 0)
  await assert.rejects(runtime.change('remote', 'https://offline.test', 1), /offline/)
  assert.equal((await runtime.status()).connected.url, 'https://one.test')
  await runtime.change('remote', 'https://two.test', 2)
  await assert.rejects(runtime.change('disconnect', null, 1), /changed/)
  assert.equal((await runtime.status()).connected.url, 'https://two.test')
  await runtime.change('disconnect', null, 3)
  const state = await runtime.status()
  assert.equal(state.bound, null)
  assert.equal(state.remoteUrl, 'https://two.test')
})

test('opening the panel restores a valid binding, falls back in order and respects disconnect', async (t) => {
  const dir = await mkdtemp(join(tmpdir(), 'od-open-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const root = join(dir, 'opendirector-connector')
  const oldHome = process.env.DSH_HOME,
    oldRoot = process.env.OPENDIRECTOR_ROOT
  process.env.DSH_HOME = dir
  process.env.OPENDIRECTOR_ROOT = dir
  t.after(() => {
    for (const [key, value] of Object.entries({ DSH_HOME: oldHome, OPENDIRECTOR_ROOT: oldRoot })) {
      if (value === undefined) delete process.env[key]
      else process.env[key] = value
    }
  })
  const desktop = 'http://127.0.0.1:18661',
    local = 'http://127.0.0.1:18662',
    remote = 'https://studio.test'
  async function publish(mode, url) {
    const folder = dir
    await mkdir(join(folder, '.opendirector'), { recursive: true })
    await writeFile(
      join(folder, '.opendirector/server.json'),
      JSON.stringify({
        version: 1,
        mode,
        url,
        workspace: folder,
        pid: process.pid,
        port: Number(new URL(url).port),
      }),
    )
  }
  await publish('desktop', desktop)
  let platform = hostPlatform()
  const live = new Set([desktop, local, remote])
  t.mock.method(globalThis, 'fetch', async (url) => {
    if (!live.has(new URL(url).origin)) throw Error('offline')
    return Response.json(
      url.endsWith('/api/health')
        ? { status: 'ok' }
        : url.endsWith('/api/updates')
          ? {
              platform,
              downloadUrl: installerSources('0.1.10', platform)[0],
              installation: 'desktop',
              current: '0.1.8',
              badge: true,
              compatible: '0.1.10',
              status: 'available',
            }
          : { info: { title: 'OpenDirector', version: '1' } },
    )
  })
  const r = await import('../runtime.js?open-test')
  const open = async () => {
    await r.change('auto', undefined, (await r.status()).revision)
    return (await r.status()).connected?.url
  }
  assert.equal((await r.status()).connected, null)
  assert.equal(await open(), desktop)
  await assert.rejects(r.change('local', null, 1), /workspaceBusy/)
  assert.equal((await r.status()).connected.url, desktop)
  await r.change('remote', remote, 2)
  assert.equal(await open(), remote)
  const offered = await r.status()
  assert.equal(offered.desktopUpdate, platform && '0.1.10')
  assert.equal(offered.desktopInstaller, installerSources('0.1.10', platform, downloadPolicy())[0])
  platform = platform === 'macOS arm64' ? 'Windows x64' : 'macOS arm64'
  assert.equal((await r.status()).desktopUpdate, undefined)
  assert.equal((await r.status()).desktopCanUpgrade, false)
  platform = hostPlatform()
  live.delete(remote)
  assert.equal(await open(), desktop)
  live.delete(desktop)
  await publish('api', local)
  assert.equal((await r.status()).desktopUpdate, undefined)
  assert.equal(await open(), local)
  assert.equal((await r.status()).shared.url, local)
  assert.equal((await r.status()).running, null)
  for (const action of ['installDesktop', 'startDesktop', 'install', 'local']) {
    const before = await r.status()
    assert.equal(before.workspaceOwner, 'local')
    await assert.rejects(r.change(action, null, before.revision), /workspaceBusy/)
    assert.deepEqual((await r.status()).connected, before.connected)
  }
  await r.change('connectLocal', local, (await r.status()).revision)
  assert.equal((await r.status()).installed, false)
  live.delete(local)
  assert.equal(await open(), undefined)
  live.add(remote)
  assert.equal(await open(), remote)
  await r.change('disconnect', null, (await r.status()).revision)
  live.add(desktop)
  assert.equal(await open(), undefined)
})

test('stop refuses a stale or foreign local service record without changing the binding', async (t) => {
  const dir = await mkdtemp(join(tmpdir(), 'od-stop-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const root = join(dir, 'opendirector-connector')
  const workspace = join(root, 'workspace')
  const folder = join(workspace, '.opendirector')
  await mkdir(folder, { recursive: true })
  const old = process.env.DSH_HOME
  process.env.DSH_HOME = dir
  const previous = process.env.OPENDIRECTOR_ROOT
  process.env.OPENDIRECTOR_ROOT = workspace
  const r = await import('../runtime.js?stop-test').finally(() => {
    if (previous === undefined) delete process.env.OPENDIRECTOR_ROOT
    else process.env.OPENDIRECTOR_ROOT = previous
    if (old === undefined) delete process.env.DSH_HOME
    else process.env.DSH_HOME = old
  })
  const url = 'http://127.0.0.1:18112'
  const record = { mode: 'api', version: 1, url, port: 18112, pid: process.pid, workspace }
  const file = join(folder, 'server.json')
  const saved = JSON.stringify({ kind: 'local', url })
  await writeFile(join(root, 'connection.json'), saved)
  const kill = t.mock.method(process, 'kill', (_, signal) => {
    if (signal === 0) return true
    throw Error('unexpected signal')
  })
  for (const candidate of [
    record,
    { ...record, pid: -1 },
    { ...record, workspace: dir },
    { ...record, port: 18113 },
  ]) {
    await writeFile(file, JSON.stringify(candidate))
    if (candidate !== record) assert.equal(await r.boundTarget({ kind: 'local' }), undefined)
    await assert.rejects(
      r.change('stop', { url, pid: candidate.pid }, (await r.status()).revision),
      /stopFailed|changed/,
    )
  }
  await assert.rejects(r.change('stop', { url, pid: 42 }, 0), /changed/)
  assert.ok(kill.mock.calls.every((call) => call.arguments[1] === 0))
  assert.equal(await readFile(join(root, 'connection.json'), 'utf8'), saved)
})

test('managed service always starts at 18000 and advances only on conflicts', async () => {
  const { freePort } = await import('../runtime.js')
  const attempts = []
  const check = async (port) => {
    attempts.push(port)
    if (port < 18003) throw Object.assign(Error('occupied'), { code: 'EADDRINUSE' })
  }
  assert.equal(await freePort(check), 18003)
  assert.deepEqual(attempts, [18000, 18001, 18002, 18003])
  assert.equal(await freePort(async () => {}), 18000)
  await assert.rejects(
    freePort(async () => {
      throw Error('denied')
    }),
    /denied/,
  )
})

test('only surface a compatible, unskipped desktop release', () => {
  const snapshot = {
    installation: 'desktop',
    current: '0.1.9',
    compatible: '0.1.10',
    latest: '0.2.0',
    status: 'available',
    badge: true,
    releaseUrl: 'https://untrusted.test',
  }
  assert.equal(desktopOffer(snapshot), '0.1.10')
  for (const change of [
    { badge: false },
    { skipped: '0.1.10' },
    { status: 'pending' },
    { installation: 'pip' },
    { compatible: '0.1.8' },
    { compatible: '0.1.9' },
    { compatible: '1.0.0-rc1' },
    { compatible: '1.0.0/other' },
  ])
    assert.equal(desktopOffer({ ...snapshot, ...change }), undefined)
})

test('read the stopped installation without starting it or guessing an ambiguous version', async (t) => {
  const dir = await mkdtemp(join(tmpdir(), 'od-versions-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const { layout } = await import('../local-runtime.js')
  const site = layout(dir).site
  assert.equal(installedVersion(dir), undefined)
  await mkdir(join(site, 'opendirector-0.1.8.dist-info'), { recursive: true })
  assert.equal(installedVersion(dir), '0.1.8')
  await mkdir(join(site, 'opendirector-0.1.10.dist-info'))
  assert.equal(installedVersion(dir), undefined)
})

test('uninstall protects a workspace nested in the managed runtime', async (t) => {
  const dir = await mkdtemp(join(tmpdir(), 'od-uninstall-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const root = join(dir, 'opendirector-connector')
  const env = join(root, 'runtime-abc123')
  const workspace = join(env, 'runtime', 'projects')
  const { layout } = await import('../local-runtime.js')
  const { site, cli } = layout(env)
  await mkdir(join(site, 'opendirector-0.1.9.dist-info'), { recursive: true })
  await mkdir(join(cli, '..'), { recursive: true })
  await mkdir(workspace, { recursive: true })
  await writeFile(join(env, 'runtime', 'pyvenv.cfg'), 'home = python')
  await writeFile(cli, '')
  await writeFile(join(workspace, 'project.json'), 'keep')
  await writeFile(join(root, 'active-runtime.json'), JSON.stringify('runtime-abc123'))
  const { DSH_HOME, OPENDIRECTOR_ROOT } = process.env
  process.env.DSH_HOME = dir
  process.env.OPENDIRECTOR_ROOT = workspace
  const r = await import('../runtime.js?uninstall-test').finally(() => {
    for (const [key, value] of Object.entries({ DSH_HOME, OPENDIRECTOR_ROOT })) {
      if (value === undefined) delete process.env[key]
      else process.env[key] = value
    }
  })
  await assert.rejects(r.change('uninstall', { id: 'runtime-abc123:0.1.9' }, 0), /uninstallFailed/)
  assert.equal(await readFile(join(workspace, 'project.json'), 'utf8'), 'keep')
})

test('local polling coalesces checks, backs off offline and compares with the installed version', async () => {
  let time = 0
  let calls = 0
  const check = localChecker(
    async () => {
      if (++calls === 1) throw Error('offline')
      return '0.1.10'
    },
    () => time,
  )
  const flush = () => new Promise((resolve) => setImmediate(resolve))
  assert.deepEqual(check(undefined), {})
  assert.equal(calls, 0)
  assert.equal(check('0.1.9').checking, true)
  assert.equal(check('0.1.9').update, undefined)
  await flush()
  time += 1799999
  assert.equal(check('0.1.9').checking, false)
  assert.equal(calls, 1)
  time++
  check('0.1.9')
  await flush()
  assert.equal(check('0.1.9').update, '0.1.10')
  assert.equal(check('0.1.10').update, undefined)
  assert.equal(check('0.2.0').update, undefined)
  assert.equal(calls, 2)
  time += 86400000
  check('0.1.9')
  assert.equal(calls, 3)
})

test('desktop download requires the specific official asset for the offered version and platform', async () => {
  const { desktopInstaller } = await import('../updates.js')
  const url =
    'https://github.com/ThinkFlowLab/OpenDirector/releases/download/v0.1.10/OpenDirector-v0.1.10-mac-arm64-adhoc.dmg'
  const snapshot = {
    installation: 'desktop',
    platform: 'macOS arm64',
    status: 'available',
    badge: true,
    current: '0.1.8',
    compatible: '0.1.10',
    downloadUrl: url,
  }
  assert.equal(desktopInstaller(snapshot), url)
  for (const change of [
    { platform: 'Windows x64' },
    { badge: false },
    { compatible: '0.1.11' },
    { downloadUrl: url.replace('github.com', 'example.org') },
    { downloadUrl: url + '?other' },
  ])
    assert.equal(desktopInstaller({ ...snapshot, ...change }), undefined)
})

test('upgrade rejects stale, missing, downgraded or unoffered targets before any service change', async () => {
  const { verifyUpgrade } = await import('../updates.js')
  const running = { pid: 22, url: 'http://127.0.0.1:18000' }
  const offer = { version: '0.1.8', update: '0.1.10' }
  verifyUpgrade(offer, offer, null)
  verifyUpgrade({ ...offer, running }, offer, running)
  for (const change of [
    { running: null },
    { running: { ...running, pid: 23 } },
    { version: '0.1.7' },
    { update: '0.1.11' },
    { update: '0.1.7' },
    { update: '1.2.3 --index-url' },
  ])
    assert.throws(() => verifyUpgrade({ ...offer, running, ...change }, offer, running), /changed/)
  assert.throws(() => verifyUpgrade({ ...offer, running }, offer, null), /changed/)
  assert.throws(() => verifyUpgrade(offer, {}, null), /changed/)
  assert.throws(() => verifyUpgrade(offer, { ...offer, update: '0.1.7' }, null), /changed/)
})

test('desktop checksum binds both the exact image and the release filename', async (t) => {
  const { verifyImage } = await import('../desktop-upgrade.js')
  const dir = await mkdtemp(join(tmpdir(), 'od-dmg-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const file = join(dir, 'sample.dmg')
  const digest = 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
  await writeFile(file, 'abc')
  await verifyImage(file, digest + '  sample.dmg\n')
  await assert.rejects(verifyImage(file, digest + '  another.dmg'), /desktopVerify/)
  await writeFile(file, 'abcd')
  await assert.rejects(verifyImage(file, digest + '  sample.dmg'), /desktopVerify/)
})

test('desktop upgrades reject stale proposals and missing offers before touching the app', async () => {
  const { upgradeDesktop } = await import('../desktop-upgrade.js')
  const target = {
    url: 'http://127.0.0.1:18000',
    version: '0.1.8',
    update: '0.1.9',
    platform: hostPlatform(),
    installer: installerSources('0.1.9', hostPlatform(), 'en-US')[0],
  }
  for (const fresh of [
    null,
    { ...target, installer: undefined },
    { ...target, installer: 'https://example.invalid/test-mac-arm64-adhoc.dmg' },
    { ...target, url: 'http://127.0.0.1:18001' },
    { ...target, update: '0.1.10' },
  ])
    await assert.rejects(
      upgradeDesktop(
        target,
        async () => fresh,
        () => assert.fail('unexpected install'),
      ),
      /changed/,
    )
})

test(
  'macOS bundle exchange is reversible with spaces and Unicode in both paths',
  {
    skip: process.platform !== 'darwin',
  },
  async (t) => {
    const { swapBundles } = await import('../desktop-upgrade.js')
    const dir = await mkdtemp(join(tmpdir(), 'od-swap-'))
    t.after(() => rm(dir, { recursive: true, force: true }))
    const first = join(dir, 'App 一.app')
    const second = join(dir, 'App 二.app')
    await Promise.all([mkdir(first), mkdir(second)])
    const marker = (path) => join(path, 'version')
    await writeFile(marker(first), 'old')
    await writeFile(marker(second), 'new')
    await swapBundles(first, second)
    assert.equal(await readFile(marker(first), 'utf8'), 'new')
    assert.equal(await readFile(marker(second), 'utf8'), 'old')
    await swapBundles(first, second)
    assert.equal(await readFile(marker(first), 'utf8'), 'old')
  },
)

test('platform and mirror policy select only compatible publisher installers', async () => {
  const { fetchInstaller } = await import('../desktop-upgrade.js')
  assert.equal(hostPlatform('linux', 'x64'), undefined)
  assert.equal(hostPlatform('win32', 'arm64'), undefined)
  assert.equal(hostPlatform('darwin', 'x64'), undefined)
  assert.deepEqual(installerSources('../other', 'macOS arm64', 'zh-CN'), [])
  assert.deepEqual(installerSources('0.1.8', 'Linux x64', 'en-US'), [])
  for (const [os, arch, platform, suffix] of [
    ['darwin', 'arm64', 'macOS arm64', 'mac-arm64-adhoc.dmg'],
    ['win32', 'x64', 'Windows x64', 'win-x64-unsigned.exe'],
  ]) {
    assert.equal(hostPlatform(os, arch), platform)
    const tail = '/releases/download/v0.1.8/OpenDirector-v0.1.8-' + suffix
    const original = 'https://github.com/ThinkFlowLab/OpenDirector' + tail
    assert.deepEqual(installerSources('0.1.8', platform, downloadPolicy()), [
      'https://atomgit.com/Allen23333/OpenDirector' + tail,
      original,
    ])
    assert.deepEqual(installerSources('0.1.8', platform), [original])
    assert.deepEqual(installerSources('0.1.8', platform, 'https://invalid.test/'), [original])
    const downloads = []
    await assert.rejects(
      fetchInstaller(
        '',
        '0.1.8',
        platform,
        undefined,
        () => {},
        async (url) => {
          downloads.push(url)
          throw Error('offline')
        },
      ),
      /offline/,
    )
    assert.deepEqual(downloads, [original + '.sha256'])
  }
})

test('desktop download stops on transport or digest failure', async (t) => {
  const { fetchInstaller } = await import('../desktop-upgrade.js')
  const dir = await mkdtemp(join(tmpdir(), 'od-download-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const hosts = []
  let bad = false
  const get = async (url, file) => {
    const host = new URL(url).hostname
    hosts.push(host)
    if (host === 'atomgit.com' && !bad) throw Error('offline')
    const name = 'OpenDirector-v0.1.8-win-x64-unsigned.exe'
    await writeFile(
      file,
      url.endsWith('.sha256')
        ? 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad  ' + name
        : bad
          ? 'bad'
          : 'abc',
    )
  }
  const policy = downloadPolicy()
  policy.mode = 'prefer-mirrors'
  policy.cooldown = 0
  policy.sources.github.mirrors = []
  const attempt = () =>
    fetchInstaller(
      dir,
      '0.1.8',
      'Windows x64',
      policy,
      () => {},
      get,
      async () => 1,
    )
  await assert.rejects(attempt(), /offline/)
  assert.deepEqual(hosts, ['atomgit.com'])
  hosts.length = 0
  bad = true
  policy.cooldown = 60
  await assert.rejects(attempt(), /desktopVerify/)
  assert.deepEqual(hosts, ['atomgit.com', 'atomgit.com'])
  hosts.length = 0
  bad = false
  await attempt()
  assert.deepEqual(hosts, ['github.com', 'github.com'])
})

test('Windows upgrade checks process identity, respects quit cancellation and verifies restart or recovery', async () => {
  const { upgradeWindows } = await import('../windows-upgrade.js')
  const target = {
    url: 'http://127.0.0.1:8000',
    workspace: 'C:/项目',
    version: '0.1.7',
    update: '0.1.8',
    installer: 'installer',
  }
  const exe = 'C:/Users/Test Name/软件/OpenDirector.exe'
  for (const mode of ['ok', 'cancel', 'changed', 'failed', 'unconfirmed']) {
    let running = true
    let count = 0
    let version = target.version
    const installs = []
    const ops = {
      owner: async () => ({ exe, pid: 10, started: mode === 'changed' ? ++count : 1 }),
      delay: async () => {
        if (!installs.length && mode !== 'cancel') running = false
      },
      running: async () => running,
      launch: async (path, args) => {
        assert.equal(path, exe)
        assert.equal(args, undefined)
        assert.equal(running, false)
        assert.ok(installs.length)
        running = true
      },
      install: async (file, path) => {
        assert.equal(path, exe)
        assert.equal(running, false)
        installs.push(file)
        if (mode === 'failed' && file === target.update) throw Error('failed')
        version = file
      },
    }
    const task = upgradeWindows(
      target,
      async () => (mode === 'unconfirmed' && installs.length ? null : { ...target, version }),
      () => {},
      async (_, v) => v,
      ops,
    )
    if (mode === 'ok') await task
    else
      await assert.rejects(
        task,
        new RegExp(
          {
            cancel: 'desktopCancelled',
            changed: 'changed',
            failed: 'desktopRestored',
            unconfirmed: 'windowsUnconfirmed',
          }[mode],
        ),
      )
    assert.deepEqual(
      installs,
      mode === 'failed' ? ['0.1.8', '0.1.7'] : ['ok', 'unconfirmed'].includes(mode) ? ['0.1.8'] : [],
    )
    assert.equal(running, true)
  }
})

import { ensureDesktop, latestDesktopVersion } from '../desktop-upgrade.js'

test('first install resolves only official stable tags and never guesses a version', async () => {
  const prefix = 'https://github.com/ThinkFlowLab/OpenDirector/releases/tag/v'
  const resolve = (location, status = 302) =>
    latestDesktopVersion('macOS arm64', async () => ({
      stdout: `HTTP/1.1 ${status} Response\r\nLocation: ${location}\r\n\r\n`,
    }))
  await assert.rejects(resolve(prefix + '1.2.3', 200), /desktopVerify/)
  await assert.rejects(resolve(prefix + '1.2.3\r\nLocation: ' + prefix + '4.5.6'), /desktopVerify/)
  assert.equal(await resolve(prefix + '1.2.3'), '1.2.3')
  assert.equal(await resolve('tag/v1.2.3', 307), '1.2.3')
  for (const url of ['https://example.org/tag/v1.2.3', prefix + '1.2.3-rc.1', prefix + '1.2.3/path'])
    await assert.rejects(resolve(url), /desktopVerify/)
  await assert.rejects(resolve(''), /desktopVerify/)
  await assert.rejects(
    latestDesktopVersion('Windows x64', async () => {
      throw Error('offline')
    }),
    /offline/,
  )
})

test('desktop first use waits for readiness, reuses installed and running apps, never installs on start', async () => {
  const calls = []
  let path, ready
  const ops = {
    installedDesktop: async () => path,
    verify: async (target) => (target === ready ? { state: 'running', install: { exe: path } } : null),
    installDesktop: async (locale) => {
      calls.push(locale)
      path = 'app'
    },
    startDesktop: async (p) => calls.push(p),
    delay: async () => {
      ready = { kind: 'desktop' }
    },
  }
  const run = (action) =>
    ensureDesktop(
      action,
      'zh-CN',
      (p) => calls.push(p),
      async () => ready,
      ops,
    )
  await assert.rejects(run('startDesktop'), /changed/)
  assert.deepEqual(calls, [])
  assert.equal(await run('installDesktop'), ready)
  assert.deepEqual(calls, ['zh-CN', 'desktopStarting', 'app'])
  calls.length = 0
  await assert.rejects(run('installDesktop'), /changed/)
  assert.deepEqual(calls, [])
  ready = null
  await run('startDesktop')
  assert.deepEqual(calls, ['desktopStarting', 'app'])
  ready = null
  ops.verify = async () => ({ state: 'running', install: { exe: 'other' } })
  await assert.rejects(run('startDesktop'), /changed/)
  ready = null
  ops.verify = async () => null
  await assert.rejects(run('installDesktop'), /changed/)
  ready = null
  ops.startDesktop = async () => {
    throw Error('open')
  }
  await assert.rejects(run('installDesktop'), /desktopStartFailed/)
  path = null
  ops.installDesktop = async () => {
    throw Error('network')
  }
  await assert.rejects(run('installDesktop'), /desktopInstallFailed/)
})

test('download progress uses final response length only, retaining bytes without a usable length', async () => {
  const { transferProgress } = await import('../desktop-upgrade.js')
  const redirect = 'HTTP/1.1 302 Found\r\nContent-Length: 120\r\n\r\n'
  assert.deepEqual(transferProgress(redirect + 'HTTP/2 200\r\ncontent-length: 800\r\n\r\n', 400), {
    bytes: 400,
    total: 800,
  })
  assert.deepEqual(transferProgress(redirect + 'HTTP/2 200\r\nTransfer-Encoding: chunked\r\n', 50), {
    bytes: 50,
  })
  assert.deepEqual(transferProgress('HTTP/2 200\r\nContent-Length: 1\r\n', 50), { bytes: 50 })
})

test('Windows setup creates missing parents and retries only into an empty directory', async (t) => {
  const { prepareInstallDirectory } = await import('../windows-upgrade.js')
  const root = await mkdtemp(join(tmpdir(), 'od-setup-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  const dir = join(root, 'Programs', 'OpenDirector')
  await prepareInstallDirectory(dir)
  await prepareInstallDirectory(dir)
  const link = join(root, 'linked')
  await symlink(dir, link, 'junction')
  await assert.rejects(prepareInstallDirectory(link), /changed/)
  await writeFile(join(dir, 'existing'), 'keep')
  await assert.rejects(prepareInstallDirectory(dir), /changed/)
  assert.equal(await readFile(join(dir, 'existing'), 'utf8'), 'keep')
})

test('uv network configuration survives without leaking unrelated credentials or overriding package sources', async () => {
  const { uvEnvironment } = await import('../updates.js')
  const network = {
    HTTPS_PROXY: 'https://proxy',
    http_proxy: 'http://proxy',
    ALL_PROXY: 'socks5://proxy',
    no_proxy: 'localhost',
    SSL_CERT_FILE: '/private/ca',
    REQUESTS_CA_BUNDLE: '/private/bundle',
    UV_NATIVE_TLS: 'true',
  }
  const result = uvEnvironment('/bin', '/home/user', {
    ...network,
    UV_INDEX_URL: 'https://wrong',
    TOKEN: 'private',
    PATH: '/other',
  })
  assert.deepEqual(result, { ...network, PATH: '/bin', HOME: '/home/user' })
})

test('Desktop exposes only verified controls and keeps installation paths and PIDs private', async () => {
  const { desktopState } = await import('../desktop-upgrade.js')
  const install = { exe: '/Applications/OpenDirector.app', version: '1.0.0' }
  const running = async () => ({
    state: 'running',
    id: 'live',
    installId: 'stable',
    install,
    owner: { pid: 42 },
  })
  const target = { installer: 'release' }
  assert.deepEqual(await desktopState(target, running), {
    desktopState: 'found',
    desktopControl: { state: 'running', id: 'live', installId: 'stable', version: '1.0.0' },
    desktopCanUpgrade: true,
  })
  assert.equal((await desktopState({}, running)).desktopCanUpgrade, false)
  assert.deepEqual(
    await desktopState(target, async () => {
      throw Error('registration')
    }),
    {
      desktopState: 'found',
      desktopControl: null,
      desktopCanUpgrade: false,
    },
  )
  const stopped = await desktopState(null, async () => ({
    state: 'stopped',
    id: 'off',
    installId: 'stable',
    install,
  }))
  assert.equal(stopped.desktopState, 'desktopStopped')
  assert.deepEqual(stopped.desktopControl, {
    state: 'stopped',
    id: 'off',
    installId: 'stable',
    version: '1.0.0',
  })
  assert.equal((await desktopState(null, async () => undefined)).desktopState, 'uninstalled')
  assert.equal((await desktopState(null, async () => null)).desktopState, 'missing')
})

test('unhealthy local services remain stoppable only with verified ownership', async () => {
  const { localPower } = await import('../runtime.js')
  const record = { url: 'http://127.0.0.1:18000', pid: 42 }
  assert.deepEqual(await localPower(record, null, async (value) => assert.equal(value, record)), {
    ...record,
    unhealthy: true,
  })
  assert.equal(
    await localPower(record, null, async () => {
      throw Error('foreign')
    }),
    null,
  )
  assert.equal(await localPower(undefined, null, async () => assert.fail()), null)
  assert.deepEqual(await localPower(record, record, async () => assert.fail()), record)
})

test('search all projects without opening one or leaking paths across connections', async (t) => {
  const home = await mkdtemp(join(tmpdir(), 'od-search-'))
  t.after(() => rm(home, { recursive: true, force: true }))
  const previous = process.env.DSH_HOME
  process.env.DSH_HOME = home
  let runtime
  try {
    runtime = await import('../runtime.js?search')
  } finally {
    if (previous === undefined) delete process.env.DSH_HOME
    else process.env.DSH_HOME = previous
  }
  const signal = new AbortController().signal
  const search = (query) => runtime.searchProjects(query, signal)
  assert.equal((await search('鲸鱼')).status, 'not_connected')
  const folder = join(home, 'opendirector-connector')
  await mkdir(folder)
  const url = 'https://studio.test'
  const file = join(folder, 'connection.json')
  const binding = JSON.stringify({ kind: 'remote', url })
  await writeFile(file, binding)
  const projects = Array.from({ length: 11 }, (_, i) => ({
    id: randomUUID().toUpperCase(),
    name: i === 10 ? 'HappyWan Ｖ２ 鲸鱼' : 'Other ' + i,
    path: '/private',
  }))
  const requests = t.mock.method(globalThis, 'fetch', async (input, opts) => {
    assert.equal(input, url + '/api/creation/projects?navigation=true')
    assert.equal(opts.method ?? 'GET', 'GET')
    return Response.json({ projects })
  })
  assert.equal((await search('  ')).status, 'invalid')
  assert.equal(requests.mock.callCount(), 0)
  const { id, name } = projects[10]
  for (const query of ['  HAPPYwan v2 ', '鲸鱼', id.toLowerCase()]) {
    assert.deepEqual(await search(query), {
      status: 'connected',
      url,
      projects: [{ id, name, modified: null }],
    })
  }
  assert.deepEqual((await search('missing')).projects, [])
  assert.equal(await readFile(file, 'utf8'), binding)
  const pending = search('鲸鱼')
  await runtime.change('disconnect', null, 0)
  assert.equal((await pending).status, 'changed')
})

test('local installation uses native Python and CLI paths on Windows and macOS', async () => {
  const { layout } = await import('../local-runtime.js')
  assert.deepEqual(layout('C:/User Data/DSH', 'win32'), {
    python: 'C:\\User Data\\DSH\\runtime\\Scripts\\python.exe',
    cli: 'C:\\User Data\\DSH\\runtime\\Scripts\\opendirector.exe',
    site: 'C:\\User Data\\DSH\\runtime\\Lib\\site-packages',
  })
  assert.deepEqual(layout('/DSH', 'darwin'), {
    python: '/DSH/runtime/bin/python',
    cli: '/DSH/runtime/bin/opendirector',
    site: '/DSH/runtime/lib/python3.12/site-packages',
  })
})

test('Windows finds uv outside a stale GUI PATH and keeps explicitly configured tools first', async () => {
  const { findTool } = await import('../runtime-tools.js')
  const { servicePath } = await import('../local-runtime.js')
  const path = servicePath('C:/User Data', '', '.;"C:/Tools Python"', 'win32', 'D:/Local')
  const installed = new Set([
    'uv.exe',
    'C:\\Tools Python\\uv.exe',
    'D:\\Local\\Microsoft\\WinGet\\Links\\uv.exe',
    'C:\\User Data\\scoop\\shims\\uv.exe',
  ])
  const find = () => findTool('uv', path, 'win32', (file) => installed.has(file))
  for (const file of [...installed].slice(1)) {
    assert.equal(find(), file)
    installed.delete(file)
  }
  assert.equal(find(), undefined)
})

test('uv preview stays offline when absent and invalid downloads never reach extraction or cache', async (t) => {
  const { privateTool } = await import('../runtime-tools.js')
  const root = await mkdtemp(join(tmpdir(), 'od uv '))
  t.after(() => rm(root, { recursive: true, force: true }))
  const { downloadPolicy } = await import('../sources.js')
  await writeFile(join(root, 'download-sources.toml'), '[policy]\nmode="official-only"')
  const policy = downloadPolicy(root)
  let requests = 0
  const get = async (_, file) => {
    requests++
    await writeFile(file, 'invalid')
  }
  assert.equal(await privateTool(root, 'uv', false, { target: 'win32-x64', get, policy }), undefined)
  assert.equal(requests, 0)
  assert.deepEqual(await readdir(root), ['download-sources.toml'])
  await assert.rejects(privateTool(root, 'uv', true, { target: 'win32-x64', get, policy }), /desktopVerify/)
  await assert.rejects(
    privateTool(root, 'ffmpeg', true, { target: 'darwin-arm64', get, policy }),
    /desktopVerify/,
  )
  assert.equal(requests, 2)
  assert.equal(await privateTool(root, 'uv', false, { target: 'win32-x64', get, policy }), undefined)
  assert.equal(
    (await readdir(root, { recursive: true })).some((name) => name.includes('.install-')),
    false,
  )
})

test('package discovery uses its selected index without switching', async (t) => {
  const { resolveWheel } = await import('../updates.js')
  const { downloadPolicy } = await import('../sources.js')
  const root = await mkdtemp(join(tmpdir(), 'od sources '))
  t.after(() => rm(root, { recursive: true, force: true }))
  await writeFile(
    join(root, 'pip'),
    `
    const index = process.argv[process.argv.indexOf('--index-url') + 1]
    if (index !== 'https://isolated-index.test/simple') process.exit(1)
    process.stdin.resume()
    process.stdin.on('end', () => console.log('opendirector==0.1.9'))
  `,
  )
  await writeFile(
    join(root, 'download-sources.toml'),
    '[policy]\nmode="custom"\nprobe_timeout_ms=100\n[sources.pip]\nmirrors=["https://isolated-index.test/simple"]',
  )
  const lookup = () => {
    const policy = downloadPolicy(root)
    if (policy.mode === 'custom') policy.selections = new Map([['pip', 'https://isolated-index.test/simple']])
    return resolveWheel(root, process.env.PATH, process.execPath, policy)
  }
  assert.equal(await lookup(), '0.1.9')
  await writeFile(join(root, 'download-sources.toml'), '[policy]\nmode="official-only"')
  await assert.rejects(lookup(), /unavailable/)
})

test('bootstrap honors the repository mirror policy and never probes disabled mirrors', async (t) => {
  const { availableMirrors, downloadPolicy, selectSource, failedSource } = await import('../sources.js')
  const dir = await mkdtemp(join(tmpdir(), 'od-policy-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const origin = 'https://github.com/'
  const custom = 'https://mirror.test/releases/'
  const read = async (mode) => {
    await writeFile(
      join(dir, 'download-sources.toml'),
      `[policy]
mode="${mode}"
probe_timeout_ms=450
[sources.github]
mirrors=["${custom}"]`,
    )
    return downloadPolicy(dir)
  }
  const measure = async (url, timeout) => {
    assert.equal(timeout, 450)
    return url.startsWith(origin) ? 1 : 5
  }
  assert.deepEqual(await selectSource(await read('auto'), 'github', 'file', measure), custom)
  assert.deepEqual(await selectSource(await read('prefer-mirrors'), 'github', 'file', measure), custom)
  const policy = await read('custom')
  assert.deepEqual(policy.sources.pypi.mirrors, [])
  const wheels = await read('auto')
  const [first, ...rest] = availableMirrors(wheels, 'pypi')
  assert.ok(first && rest.length)
  failedSource(wheels, 'pypi', first)
  assert.deepEqual(availableMirrors(await read('auto'), 'pypi'), rest)
  assert.deepEqual(await selectSource(policy, 'github', 'file', measure), custom)
  policy.selections = new Map()
  assert.equal(await selectSource(policy, 'github', 'file', measure), custom)
  failedSource(policy, 'github', custom)
  assert.equal(await selectSource(policy, 'github', 'other', () => assert.fail()), custom)
  policy.selections = new Map()
  assert.deepEqual(await selectSource(policy, 'github', 'file', measure), origin)
  for (const mode of ['official-only', 'invalid']) {
    const restricted = await read(mode)
    assert.deepEqual(await selectSource(restricted, 'pip', '/opendirector/', () => assert.fail()), 'https://pypi.org/simple')
    assert.deepEqual(restricted.sources.python.mirrors, [])
  }
})
