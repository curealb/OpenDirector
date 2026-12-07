import { readFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { ConfigError } from './errors.js'

export const DEFAULT_BASE_URL = 'http://127.0.0.1:8000'
export const SUPPORTED_LOCALES = ['en-US', 'zh-CN']
const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1', '[::1]'])

export function defaultDiscoveryPaths({
  platform = process.platform,
  env = process.env,
  home = homedir(),
} = {}) {
  const paths = []
  const explicitRoot = typeof env.OPENDIRECTOR_ROOT === 'string' ? env.OPENDIRECTOR_ROOT.trim() : ''
  if (explicitRoot) {
    paths.push(join(explicitRoot, '.opendirector', 'server.json'))
  }
  if (platform === 'darwin') {
    paths.push(join(home, 'Library', 'Application Support', 'OpenDirector', 'workspace', '.opendirector', 'server.json'))
  } else if (platform === 'win32') {
    const appData = typeof env.APPDATA === 'string' && env.APPDATA.trim()
      ? env.APPDATA.trim()
      : join(home, 'AppData', 'Roaming')
    paths.push(join(appData, 'OpenDirector', 'workspace', '.opendirector', 'server.json'))
  } else {
    const configHome = typeof env.XDG_CONFIG_HOME === 'string' && env.XDG_CONFIG_HOME.trim()
      ? env.XDG_CONFIG_HOME.trim()
      : join(home, '.config')
    paths.push(join(configHome, 'OpenDirector', 'workspace', '.opendirector', 'server.json'))
  }
  return [...new Set(paths)]
}

function defaultProcessAlive(pid) {
  try {
    process.kill(pid, 0)
    return true
  } catch (error) {
    return error?.code === 'EPERM'
  }
}

export function discoverDesktopUrl({
  paths = defaultDiscoveryPaths(),
  readFile = (path) => readFileSync(path, 'utf8'),
  isProcessAlive = defaultProcessAlive,
} = {}) {
  for (const path of paths) {
    let parsed
    try {
      parsed = JSON.parse(readFile(path))
    } catch {
      continue
    }
    if (!parsed || typeof parsed !== 'object' || parsed.version !== 1 || typeof parsed.url !== 'string') {
      continue
    }
    if (Number.isInteger(parsed.pid) && parsed.pid > 0 && !isProcessAlive(parsed.pid)) {
      continue
    }
    try {
      const normalized = normalizeUrl(parsed.url, 'baseUrl')
      const url = new URL(normalized)
      if (url.protocol === 'http:' && LOOPBACK_HOSTS.has(url.hostname) && url.port !== '') {
        return normalized
      }
    } catch {
      continue
    }
  }
  return null
}

export function normalizeUrl(value, field) {
  const raw = typeof value === 'string' ? value.trim() : ''
  if (!raw) throw new ConfigError('config.required', { field })
  if (/\s/.test(raw)) throw new ConfigError('config.urlInvalid', { field })
  let url
  try {
    url = new URL(raw)
  } catch {
    throw new ConfigError('config.urlInvalid', { field })
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') {
    throw new ConfigError('config.urlScheme', { field })
  }
  if (url.username || url.password) {
    throw new ConfigError('config.urlCredentials', { field })
  }
  if (url.search || url.hash) {
    throw new ConfigError('config.urlQuery', { field })
  }
  if (!url.hostname) throw new ConfigError('config.urlInvalid', { field })
  if (/[?#]/.test(raw)) throw new ConfigError('config.urlQuery', { field })
  return raw.replace(/\/+$/, '')
}

export function resolveConfig(input = {}, { discoverUrl = discoverDesktopUrl } = {}) {
  const explicitBase = input.baseUrl != null && (typeof input.baseUrl !== 'string' || input.baseUrl.trim() !== '')
  const autoDiscoverBaseUrl = !explicitBase
  const baseUrl = explicitBase
    ? normalizeUrl(input.baseUrl, 'baseUrl')
    : (discoverUrl() ?? DEFAULT_BASE_URL)
  const explicitCanvas = input.canvasBaseUrl != null && (typeof input.canvasBaseUrl !== 'string' || input.canvasBaseUrl.trim() !== '')
  const canvasBaseUrl = explicitCanvas
    ? normalizeUrl(input.canvasBaseUrl, 'canvasBaseUrl')
    : baseUrl
  const locale = input.locale ?? 'en-US'
  if (!SUPPORTED_LOCALES.includes(locale)) {
    throw new ConfigError('config.locale', { value: String(locale) })
  }
  const requestTimeoutMs = input.requestTimeoutMs ?? 30000
  if (!Number.isFinite(requestTimeoutMs) || requestTimeoutMs <= 0) {
    throw new ConfigError('config.timeout', { value: String(requestTimeoutMs) })
  }
  return {
    baseUrl,
    canvasBaseUrl,
    locale,
    requestTimeoutMs,
    autoDiscoverBaseUrl,
    explicitCanvasBaseUrl: explicitCanvas,
  }
}
