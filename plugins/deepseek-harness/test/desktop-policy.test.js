import { execFile } from 'node:child_process'
import { createServer } from 'node:http'
import { promisify } from 'node:util'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { latestDesktopVersion, fetchInstaller } from '../desktop-upgrade.js'
import { upgradeStoppedWindows } from '../windows-upgrade.js'
import { downloadPolicy } from '../sources.js'

test('configured proxies transport metadata and installer bytes but cannot authorize a checksum', async (t) => {
  const dir = await mkdtemp(join(tmpdir(), 'od-policy-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  await writeFile(
    join(dir, 'download-sources.toml'),
    '[policy]\nmode="custom"\n[sources.github]\nmirrors=["https://proxy.test/"]',
  )
  const policy = downloadPolicy(dir)
  const platform = 'Windows x64'
  const measure = async () => 1
  const version = await latestDesktopVersion(
    platform,
    async (_, args) => {
      assert.equal(args.at(-1), 'https://proxy.test/ThinkFlowLab/OpenDirector/releases/latest')
      return {
        stdout:
          'HTTP/1.1 200 Connection established\r\n\r\nHTTP/2 302\r\nlocation: https://github.com/ThinkFlowLab/OpenDirector/releases/tag/v1.2.3\r\n\r\n',
      }
    },
    policy,
    measure,
  )
  const hosts = []
  await fetchInstaller(
    dir,
    version,
    platform,
    policy,
    () => {},
    async (url, path) => {
      hosts.push(new URL(url).hostname)
      await writeFile(
        path,
        url.endsWith('.sha256')
          ? 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad  OpenDirector-v1.2.3-win-x64-unsigned.exe'
          : 'abc',
      )
    },
    measure,
  )
  assert.deepEqual(hosts, ['github.com', 'proxy.test'])
})

test('stopped Windows upgrade verifies final registration and restores a removed installation without launching it', async () => {
  const exe = 'C:/OpenDirector.exe'
  const target = { id: 'original', version: '1.0.0', update: '1.0.1' }
  let version = target.version
  const snapshot = async () => version && { id: 'original', state: 'stopped', install: { exe, version } }
  const apply = async (_, v) => v
  const upgrade = (install) => upgradeStoppedWindows(target, exe, snapshot, () => {}, apply, install)
  await upgrade(async (v) => {
    version = v
  })
  assert.equal(version, target.update)
  await assert.rejects(
    upgrade(async () => assert.fail()),
    /changed/,
  )
  version = target.version
  await assert.rejects(
    upgrade(async (v) => {
      version = v === target.update ? undefined : v
    }),
    /desktopRestored/,
  )
  assert.equal(version, target.version)
})

test('running Desktop tries alternate metadata only on outage and honors skipped or disabled updates', async () => {
  const { runningOffer } = await import('../desktop-upgrade.js')
  const metadata = { current: '1.0.0', error: 'network', platform: 'Windows x64' }
  const check = () => ({ update: '1.0.1' })
  assert.equal(runningOffer(metadata, {}, check).update, '1.0.1')
  assert.equal(runningOffer({ ...metadata, skipped: '1.0.1' }, {}, check).update, undefined)
  assert.equal(runningOffer({ ...metadata, automatic: false }, {}, () => assert.fail()).update, undefined)
})

test('system curl resolves the stable Windows installer using one HEAD response', async (t) => {
  const methods = []
  const server = createServer((request, response) => {
    methods.push(request.method)
    response.writeHead(302, { Location: 'https://github.com/ThinkFlowLab/OpenDirector/releases/tag/v1.2.3' })
    response.end()
  })
  await new Promise((ready) => server.listen(0, '127.0.0.1', ready))
  t.after(() => server.close())
  const version = await latestDesktopVersion('Windows x64', (curl, args, options) => {
    const url = 'http://127.0.0.1:' + server.address().port + '/latest'
    return promisify(execFile)(curl, [...args.slice(0, -1), url], options)
  })
  assert.equal(version, '1.2.3')
  assert.deepEqual(methods, ['HEAD'])
})

test('HTML instead of a release redirect falls back without pinning the installer source', async () => {
  const policy = { ...downloadPolicy(), selections: new Map() }
  const hosts = []
  const version = await latestDesktopVersion(
    'Windows x64',
    async (_, args) => {
      const host = new URL(args.at(-1)).hostname
      hosts.push(host)
      return {
        stdout:
          host === 'atomgit.com' ? 'HTTP/1.1 200 OK\r\n\r\n' : 'HTTP/2 302\r\nLocation: tag/v1.2.3\r\n\r\n',
      }
    },
    policy,
    async (url) => (url.startsWith('https://atomgit.com/') ? 1 : 2),
  )
  assert.equal(version, '1.2.3')
  assert.deepEqual(hosts, ['atomgit.com', 'gh-proxy.com'])
  assert.equal(policy.selections.has('desktop'), false)
})
