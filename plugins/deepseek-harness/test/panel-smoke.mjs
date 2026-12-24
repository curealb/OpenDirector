import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright-core')
const { buildSync } = createRequire(import.meta.url)('esbuild')
const harness = buildSync({
  bundle: true,
  write: false,
  nodePaths: createRequire(import.meta.url).resolve.paths('react'),
  stdin: {
    resolveDir: process.cwd(),
    contents: `
 import React from 'react'
 import {createRoot} from 'react-dom/client'
 window.__ModuleLoader__={load(module){
  let Panel,strings
  module.factory(()=>React).apply({
   effect:fn=>fn(),
   locale:{register:(_,s)=>strings=s,bind:()=>key=>strings[window.language][key]},
   slots:{inject:(_,fn)=>fn(),register:({name},component)=>{if(name==='main')Panel=component}},
  })
  createRoot(document.body).render(React.createElement(Panel))
 }}
 `,
  },
}).outputFiles[0].text
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH })
try {
  const page = await browser.newPage({ viewport: { width: 800, height: 540 } })
  page.setDefaultTimeout(4000)
  page.on('pageerror', (err) => {
    throw err
  })
  const power = page.getByRole('switch')
  const click = (label) => page.getByRole('button', { name: label, exact: true }).click()
  const running = { url: 'http://127.0.0.1:8142', pid: 412 }
  const desktop = { id: 'desktop', version: '0.1.8' }
  async function mount(language, state) {
    await page.goto('about:blank')
    await page.evaluate(
      ({ language, state }) => {
        window.language = language
        window.fetch = async (_, options) => {
          if (options?.method === 'POST') window.sent = JSON.parse(options.body)
          return Response.json({ nonce: 'test', revision: 7, pluginVersion: '0.2.5', ...state })
        }
      },
      { language, state },
    )
    await page.addScriptTag({ content: harness })
    await page.addScriptTag({ path: fileURLToPath(new URL('../client.js', import.meta.url)) })
    await page.locator('.odc-trigger').waitFor()
  }
  async function sent() {
    await page.waitForFunction(() => window.sent)
    return page.evaluate(() => window.sent)
  }
  for (const lang of ['zh', 'en']) {
    const zh = lang === 'zh'
    const restart = zh ? '重启' : 'Restart'
    await mount(lang, {
      installed: true,
      running,
      workspaceOwner: 'local',
      desktopState: 'desktopStopped',
      desktopControl: { ...desktop, state: 'stopped' },
    })
    const plugin = page.locator('.odc header .odc-plugin')
    await plugin.waitFor()
    assert.equal(await plugin.innerText(), 'dsh-opendirector v0.2.5')
    await page.locator('.odc-trigger').click()
    const labels = zh ? ['桌面应用', '后台服务', '远程服务'] : ['Desktop app', 'Background service', 'Remote service']
    const items = page.getByRole('menuitemradio')
    await items.first().waitFor()
    assert.deepEqual((await items.allInnerTexts()).map((text) => text.split('\n')[0].trim()), labels)
    await page.locator('[data-kind=desktop]').click()
    assert(await power.isDisabled())
    await page.getByText(zh ? '卸载桌面应用' : 'Uninstall desktop app', { exact: true }).waitFor()
    await click(zh ? '连接后台服务' : 'Connect to background service')
    assert.deepEqual(await sent(), { action: 'connectLocal', input: running.url, revision: 7 })
    await page.setViewportSize({ width: 420, height: 540 })
    await mount(lang, { installed: true, running, pluginVersion: '0.3.1' })
    assert.equal(await plugin.innerText(), 'dsh-opendirector v0.3.1')
    assert(await page.locator('.odc header').evaluate((header) => header.scrollWidth <= header.clientWidth))
    await page.setViewportSize({ width: 800, height: 540 })
    await power.click()
    await click(restart)
    assert.deepEqual(await sent(), { action: 'restart', input: running, revision: 7 })
    await mount(lang, {
      bound: { kind: 'desktop' },
      desktopControl: { ...desktop, state: 'running', unhealthy: true },
    })
    await page.getByText(zh ? '进程运行中 · 服务无响应' : 'Running · Not responding').waitFor()
    await page.getByText(zh ? /关闭窗口.*断开.*开关.*重启/ : /Closing the window.*disconnecting.*switch.*restart/).waitFor()
    await power.click()
    const warning = page.getByRole('alertdialog')
    await warning.getByText(zh ? /退出.*停止.*重启.*重新连接.*保留/ : /Quit.*stops.*Restart.*reconnects.*kept/).waitFor()
    await click(zh ? '取消' : 'Cancel')
    assert.equal(await page.evaluate(() => window.sent), undefined)
    await power.click()
    await click(restart)
    assert.equal((await sent()).action, 'restartDesktop')
    await mount(lang, {
      desktop: { version: desktop.version, url: running.url },
      desktopControl: { ...desktop, state: 'running', external: true },
    })
    assert.equal(await power.count(), 0)
    await click(zh ? '接管桌面应用' : 'Manage desktop app')
    assert.equal(await page.evaluate(() => window.sent), undefined)
    await click(zh ? '允许' : 'Allow')
    assert.deepEqual(await sent(), { action: 'adoptDesktop', input: { id: 'desktop' }, revision: 7 })
    const offer = { ...desktop, update: '0.1.9', stopped: true }
    await mount(lang, {
      bound: { kind: 'desktop' },
      desktopState: 'desktopStopped',
      desktopControl: { ...desktop, state: 'stopped' },
      desktopCanUpgrade: true,
      desktopStoppedOffer: offer,
    })
    await click(zh ? '立即升级' : 'Upgrade now')
    await click(zh ? '确认升级' : 'Confirm upgrade')
    assert.deepEqual(await sent(), {
      action: 'upgradeDesktop',
      input: { ...offer, revision: 7 },
      revision: 7,
    })
    await mount(lang, { workspaceOwner: 'local', installed: true })
    await page.getByText(zh ? '进程运行中 · 服务无响应' : 'Running · Not responding').waitFor()
    assert.equal(await power.count(), 0)
    await mount(lang, { active: 'local', phase: 'downloading', installation: { updatedAt: Date.now() - 180000 } })
    await page.getByText(zh ? /上次进展.*仍在运行/ : /Last progress.*still running/).waitFor()
    await page.getByText(zh ? /两分钟.*网络和磁盘/ : /two minutes.*network and disk/i).waitFor()
    assert.equal(await page.getByRole('button', { name: zh ? '安装并启动' : 'Install and start' }).count(), 0)
    await mount(lang, { localError: 'downloadFailed', desktopState: 'uninstalled' })
    await click(zh ? '查看桌面应用' : 'Review desktop app')
    assert.equal(await page.evaluate(() => window.sent), undefined)
    await click(zh ? '下载安装' : 'Download and install')
    assert.equal((await sent()).action, 'installDesktop')
    await mount(lang, { interrupted: 'restart' })
    await click(zh ? '知道了' : 'Dismiss')
    assert.equal((await sent()).action, 'acknowledge')
    console.log(lang, 'panel lifecycle passed')
  }
} finally {
  await browser.close()
}
