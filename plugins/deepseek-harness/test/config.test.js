import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { OpenDirectorClient } from '../src/client.js'
import { DEFAULT_BASE_URL, discoverDesktopUrl, resolveConfig } from '../src/config.js'
import { createMessages } from '../src/i18n.js'

test('invalid URL diagnostics retain the field and reason without storing or displaying secrets', () => {
  for (const value of [
    'https://user:private-password@example.invalid',
    'https://example.invalid/?token=private-query-token',
    'https://example.invalid/?',
    'https://example.invalid/#',
    'malformed private-invalid-token',
    'file:///private-scheme-token',
  ]) {
    assert.throws(() => resolveConfig({ baseUrl: value }), error => {
      assert.deepEqual(error.params, { field: 'baseUrl' })
      for (const locale of ['en-US', 'zh-CN']) {
        const message = createMessages(locale)(error.key, error.params)
        assert.match(message, /baseUrl/)
        assert.doesNotMatch(message, /private-|example\.invalid|\{value\}/)
      }
      return true
    })
  }
})

test('discoverDesktopUrl reads a live loopback server.json and ignores stale or foreign entries', () => {
  const root = mkdtempSync(join(tmpdir(), 'od-dsh-discovery-'))
  try {
    const stateDir = join(root, '.opendirector')
    mkdirSync(stateDir, { recursive: true })
    const file = join(stateDir, 'server.json')

    writeFileSync(file, JSON.stringify({
      version: 1,
      mode: 'desktop',
      url: 'http://127.0.0.1:18001',
      port: 18001,
      pid: process.pid,
      workspace: root,
    }))
    assert.equal(discoverDesktopUrl({ paths: [file] }), 'http://127.0.0.1:18001')

    assert.equal(discoverDesktopUrl({ paths: [file], isProcessAlive: () => false }), null)

    writeFileSync(file, JSON.stringify({
      version: 1,
      mode: 'desktop',
      url: 'https://evil.example:18001',
      port: 18001,
      pid: process.pid,
    }))
    assert.equal(discoverDesktopUrl({ paths: [file] }), null)
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})

test('auto-discovery follows stepped Desktop ports when baseUrl is omitted and respects explicit baseUrl', async () => {
  let discovered = 'http://127.0.0.1:18001'
  const autoConfig = resolveConfig({ baseUrl: '' }, { discoverUrl: () => discovered })
  assert.equal(autoConfig.autoDiscoverBaseUrl, true)
  assert.equal(autoConfig.baseUrl, 'http://127.0.0.1:18001')

  const calls = []
  const client = new OpenDirectorClient(autoConfig, {
    discoverUrl: () => discovered,
    fetchImpl: async (url) => {
      calls.push(url)
      return new Response(JSON.stringify({ projects: [] }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    },
  })
  await client.listProjects()
  assert.equal(calls[0], 'http://127.0.0.1:18001/api/creation/projects')
  assert.equal(client.canvasUrl('00000000-0000-4000-8000-000000000001'), 'http://127.0.0.1:18001/ai-canvas/00000000-0000-4000-8000-000000000001')

  discovered = 'http://127.0.0.1:18002'
  await client.listProjects()
  assert.equal(calls[1], 'http://127.0.0.1:18002/api/creation/projects')

  discovered = null
  assert.equal(client.baseUrl, DEFAULT_BASE_URL)

  const explicitConfig = resolveConfig({ baseUrl: 'http://127.0.0.1:9000' }, { discoverUrl: () => 'http://127.0.0.1:18001' })
  assert.equal(explicitConfig.autoDiscoverBaseUrl, false)
  assert.equal(explicitConfig.baseUrl, 'http://127.0.0.1:9000')
})
