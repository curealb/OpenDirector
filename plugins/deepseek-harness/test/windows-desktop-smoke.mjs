import assert from 'node:assert/strict'
import { mkdir, mkdtemp, readFile, realpath, writeFile } from 'node:fs/promises'
import { join, resolve } from 'node:path'
import { execFileSync } from 'node:child_process'

assert.equal(process.platform, 'win32')
assert.equal(process.env.GITHUB_ACTIONS, 'true')
const base = await realpath(await mkdtemp(join(process.env.RUNNER_TEMP, 'dsh-native-')))
const install = join(base, 'Desktop')
const projects = join(base, 'Custom Studio')
const data = join(base, 'Data')
await mkdir(projects)
await mkdir(data)
await writeFile(join(data, 'project-location.json'), JSON.stringify({ initialize: projects }))
process.env.DSH_HOME = join(base, 'Profile')
process.env.OPENDIRECTOR_DESKTOP_DATA = data
process.env.OPENDIRECTOR_ROOT = join(data, 'workspace')
const { registeredWindowsInstall } = await import('../windows-upgrade.js')
const { status, change, listProjects, connectionInfo } = await import('../runtime.js')
const projectId = crypto.randomUUID()
const manifest = join(projects, 'projects', projectId, 'project.json')

async function command(action, input) {
  const state = await status()
  await change(action, input, state.revision)
  const next = await status()
  console.log(action, next.desktopState, next.desktopControl?.version)
  return next
}

for (const first of [true, false]) {
  assert.equal(await registeredWindowsInstall(), null)
  execFileSync(resolve(process.argv[2]), ['/S', '/currentuser', '/D=' + install], {
    timeout: 240000,
    windowsVerbatimArguments: true,
  })
  const expected = join(install, 'OpenDirector.exe')
  assert.equal((await registeredWindowsInstall()).exe.toLowerCase(), expected.toLowerCase())
  let state = await command('startDesktop')
  assert.equal(state.connected.kind, 'desktop')
  assert.equal(state.desktopControl.external, false)
  if (first) {
    execFileSync('pwsh.exe', ['-NoProfile', '-NonInteractive', '-Command', `
$ErrorActionPreference = 'Stop'
$user = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
foreach ($dir in @($env:OD_INFERENCE, (Join-Path $env:OD_INFERENCE 'logs'))) {
  $acl = Get-Acl -LiteralPath $dir
  $rules = $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])
  if (!$acl.AreAccessRulesProtected) { throw "Inherited ACL on $dir" }
  $expected = @($user, 'S-1-5-18', 'S-1-5-32-544')
  if (Compare-Object $expected @($rules | ForEach-Object { $_.IdentityReference.Value })) {
    throw "Unexpected principals on $dir"
  }
  foreach ($rule in $rules) {
    if ($rule.AccessControlType -ne 'Allow' -or $rule.FileSystemRights -ne 'FullControl' -or
        [int]$rule.InheritanceFlags -ne 3 -or [int]$rule.PropagationFlags -ne 0) {
      throw "Incorrect private directory access on $dir"
    }
  }
}
`], { env: { ...process.env, OD_INFERENCE: join(projects, '.opendirector', 'local-inference') } })
    const response = await fetch(state.connected.url + '/api/creation/projects/' + projectId + '/commands', {
      method: 'POST',
      headers: { 'X-OpenDirector-Request': '1', 'Content-Type': 'application/json' },
      body: JSON.stringify({
        type: 'project.create',
        commandId: crypto.randomUUID(),
        projectId,
        payload: { name: 'DSH Windows' },
      }),
    })
    assert.equal((await response.json()).status, 'applied')
    const id = state.desktopControl.id
    const url = state.connected.url
    state = await command('disconnect')
    assert.ok(!state.connected)
    assert.equal(state.desktopControl.id, id)
    await assert.rejects(listProjects(url, AbortSignal.timeout(15000)), /changed/)
    const direct = await fetch(url + '/api/creation/projects?navigation=true', {
      headers: { 'X-OpenDirector-Request': '1' },
      redirect: 'error',
      signal: AbortSignal.timeout(15000),
    })
    assert.ok(direct.ok)
    assert.ok((await direct.json()).projects.some((row) => row.id === projectId))
    state = await command('desktop', url)
    assert.equal(state.connected.url, url)
    assert.equal(state.desktopControl.id, id)
    assert.ok((await listProjects(url, AbortSignal.timeout(15000))).some((row) => row.id === projectId))
    state = await command('restartDesktop', { id })
    assert.equal(state.connected.kind, 'desktop')
    assert.notEqual(state.desktopControl.id, id)
  }
  const info = await connectionInfo('', AbortSignal.timeout(30000))
  assert.equal(info.status, 'connected')
  assert.ok(info.catalog.length)
  const rows = await listProjects(state.connected.url, AbortSignal.timeout(15000))
  assert.ok(rows.some((row) => row.id === projectId && row.name === 'DSH Windows'))
  console.log(first ? 'Created and restarted' : 'Reopened after reinstall', projectId)
  const stopped = await command('stopDesktop', { id: state.desktopControl.id })
  assert.equal(stopped.desktopControl.state, 'stopped')
  const before = await readFile(manifest)
  assert.equal((await registeredWindowsInstall()).exe.toLowerCase(), expected.toLowerCase())
  const removed = await command('uninstallDesktop', { id: stopped.desktopControl.id })
  assert.equal(removed.desktopState, 'uninstalled')
  assert.deepEqual(await readFile(manifest), before)
}
