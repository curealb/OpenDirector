import { spawn } from 'node:child_process';

const START_MARKER = '__OPENDIRECTOR_PATH_START__';
const END_MARKER = '__OPENDIRECTOR_PATH_END__';
const PROBE_COMMAND = `printf '${START_MARKER}\\n'; /usr/bin/env; printf '${END_MARKER}\\n'`;

export function extractShellPath(output) {
  const start = output.lastIndexOf(START_MARKER);
  if (start === -1) return null;
  const end = output.indexOf(END_MARKER, start + START_MARKER.length);
  if (end === -1) return null;
  const block = output.slice(start + START_MARKER.length, end);
  for (const line of block.split(/\r?\n/)) {
    if (line.startsWith('PATH=')) return line.slice(5);
  }
  return null;
}

export function mergePath(segments, { platform = process.platform } = {}) {
  const sep = platform === 'win32' ? ';' : ':';
  const seen = new Set();
  const entries = [];
  for (const segment of segments) {
    if (typeof segment !== 'string' || !segment) continue;
    for (const raw of segment.split(sep)) {
      if (!raw) continue;
      const key = platform === 'win32' ? raw.toLowerCase() : raw;
      if (seen.has(key)) continue;
      seen.add(key);
      entries.push(raw);
    }
  }
  return entries.join(sep);
}

function candidateShells(platform, env) {
  const fallback = platform === 'darwin' ? '/bin/zsh' : '/bin/sh';
  const configured = env?.SHELL;
  if (typeof configured === 'string' && configured.startsWith('/') && configured !== fallback) {
    return [configured, fallback];
  }
  return [fallback];
}

function runShellProbe(shell, args, env, timeoutMs) {
  return new Promise((resolve, reject) => {
    const child = spawn(shell, args, {
      env: { ...env, TERM: 'dumb' },
      stdio: ['ignore', 'pipe', 'ignore'],
      detached: true,
    });
    let output = '';
    let settled = false;
    const finish = (error, value) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      if (error) reject(error);
      else resolve(value);
    };
    const killGroup = () => {
      if (child.pid) {
        try {
          process.kill(-child.pid, 'SIGKILL');
          return;
        } catch {}
      }
      try { child.kill('SIGKILL'); } catch {}
    };
    const timer = setTimeout(() => {
      killGroup();
      finish(new Error(`Shell PATH probe timed out after ${timeoutMs}ms`));
    }, timeoutMs);
    child.stdout.setEncoding('utf8');
    child.stdout.on('data', chunk => {
      output += chunk;
      if (output.length > 1024 * 1024) {
        killGroup();
        finish(new Error('Shell PATH probe exceeded output limit'));
      }
    });
    child.once('error', error => finish(error));
    child.once('close', code => {
      if (code !== 0) finish(new Error(`Shell PATH probe exited (${code})`));
      else finish(null, output);
    });
  });
}

export async function resolveUserShellPath({
  platform = process.platform,
  env = process.env,
  probe = runShellProbe,
  timeoutMs = 3000,
  log,
} = {}) {
  if (platform === 'win32') return null;
  let lastError;
  for (const shell of candidateShells(platform, env)) {
    for (const args of [['-ilc', PROBE_COMMAND], ['-lc', PROBE_COMMAND]]) {
      try {
        const output = await probe(shell, args, env, timeoutMs);
        const resolved = extractShellPath(output);
        if (resolved) return resolved;
        lastError = new Error('Shell PATH probe returned no PATH entry');
      } catch (error) {
        lastError = error;
      }
    }
  }
  if (lastError) log?.write(`User shell PATH probe failed: ${lastError.message}\n`);
  return null;
}

export function buildHostEnv({
  runtimeBin,
  workspace,
  platform = process.platform,
  env = process.env,
  userPath = null,
} = {}) {
  const result = {};
  const sep = platform === 'win32' ? ';' : ':';
  let existingPath = '';
  let pathKey = 'PATH';
  for (const [key, value] of Object.entries(env ?? {})) {
    if (platform === 'win32' ? key.toLowerCase() === 'path' : key === 'PATH') {
      if (typeof value === 'string' && value) {
        existingPath = existingPath ? `${existingPath}${sep}${value}` : value;
      }
      if (platform === 'win32') pathKey = key;
      continue;
    }
    result[key] = value;
  }
  if (workspace) result.OPENDIRECTOR_ROOT = workspace;
  result[pathKey] = mergePath([runtimeBin, userPath, existingPath], { platform });
  return result;
}

export async function resolveHostEnv({
  runtimeBin,
  workspace,
  platform = process.platform,
  env = process.env,
  probe = runShellProbe,
  timeoutMs = 3000,
  log,
} = {}) {
  const userPath = await resolveUserShellPath({ platform, env, probe, timeoutMs, log });
  return buildHostEnv({ runtimeBin, workspace, platform, env, userPath });
}
