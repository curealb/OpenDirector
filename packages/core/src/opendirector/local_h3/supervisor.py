"""Process lifecycle for the managed ComfyUI server (loopback only)."""
from __future__ import annotations

import json
import logging
import os
import secrets
import signal
import socket
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from opendirector import local_hardware
from opendirector.local_h3 import hardware
from opendirector.local_h3.errors import LocalH3Error
from opendirector.local_h3.installer import Installer, Layout

logger = logging.getLogger(__name__)

_AUTH_NODE = '''"""Loopback token gate for the managed OpenDirector runtime."""
import os

from aiohttp import web
from server import PromptServer

TOKEN = os.environ.get("OPENDIRECTOR_H3_TOKEN", "")
PROTECTED = ("/prompt", "/queue", "/history", "/view", "/upload", "/interrupt", "/api/")


@web.middleware
async def require_open_director_token(request, handler):
    if TOKEN and request.path.startswith(PROTECTED):
        if request.headers.get("X-OpenDirector-Token") != TOKEN:
            return web.json_response({"error": "unauthorized"}, status=401)
    return await handler(request)


_prompt_server = getattr(PromptServer, "instance", None)
if _prompt_server is not None:
    _prompt_server.app.middlewares.append(require_open_director_token)
'''


def _port_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(('127.0.0.1', port))
            return True
        except OSError:
            return False


def _decode_output(data) -> str:
    if data is None:
        return ''
    if isinstance(data, str):
        return data
    for encoding in ('utf-8', 'mbcs', 'latin-1'):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode('utf-8', 'replace')


def _command_output(args: list[str], timeout: float = 15.0, env: dict | None = None) -> str:
    """Read diagnostic command output as bytes; console codepages vary."""
    try:
        process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   stdin=subprocess.DEVNULL, env=env)
    except OSError:
        return ''
    try:
        data, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        return ''
    except (OSError, subprocess.SubprocessError):
        return ''
    return _decode_output(data)


def _pid_on_port(port: int) -> int:
    output = _command_output(['netstat', '-ano', '-p', 'tcp'])
    suffix = f':{port}'
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].endswith(suffix) and parts[3].upper() == 'LISTENING':
            try:
                return int(parts[4])
            except ValueError:
                return 0
    return 0


def _terminate(pid: int) -> None:
    try:
        if os.name == 'nt':
            subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'],
                           capture_output=True, text=True)
        else:
            os.kill(pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass


def _guard_child(process: subprocess.Popen):
    """Kill the runtime with its parent on Windows, even without a clean exit."""
    if os.name != 'nt':
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                     wintypes.LPVOID, wintypes.DWORD]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL

        class IoCounters(ctypes.Structure):
            _fields_ = [('ReadOperationCount', ctypes.c_ulonglong),
                        ('WriteOperationCount', ctypes.c_ulonglong),
                        ('OtherOperationCount', ctypes.c_ulonglong),
                        ('ReadTransferCount', ctypes.c_ulonglong),
                        ('WriteTransferCount', ctypes.c_ulonglong),
                        ('OtherTransferCount', ctypes.c_ulonglong)]

        class BasicLimits(ctypes.Structure):
            _fields_ = [('PerProcessUserTimeLimit', ctypes.c_int64),
                        ('PerJobUserTimeLimit', ctypes.c_int64),
                        ('LimitFlags', wintypes.DWORD),
                        ('MinimumWorkingSetSize', ctypes.c_size_t),
                        ('MaximumWorkingSetSize', ctypes.c_size_t),
                        ('ActiveProcessLimit', wintypes.DWORD),
                        ('Affinity', ctypes.c_size_t),
                        ('PriorityClass', wintypes.DWORD),
                        ('SchedulingClass', wintypes.DWORD)]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [('BasicLimitInformation', BasicLimits),
                        ('IoInfo', IoCounters),
                        ('ProcessMemoryLimit', ctypes.c_size_t),
                        ('JobMemoryLimit', ctypes.c_size_t),
                        ('PeakProcessMemoryUsed', ctypes.c_size_t),
                        ('PeakJobMemoryUsed', ctypes.c_size_t)]

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = ExtendedLimits()
        info.BasicLimitInformation.LimitFlags = 0x2000
        if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            kernel32.CloseHandle(job)
            return None
        if not kernel32.AssignProcessToJobObject(job, int(process._handle)):
            kernel32.CloseHandle(job)
            return None
        return job
    except (OSError, AttributeError):
        return None


def low_memory_args() -> list[str]:
    """Pinned memory and async offload need more RAM than a 32 GB laptop has."""
    ram = local_hardware.host().memory_bytes
    if ram and ram < 48 * 1024 ** 3:
        return ['--cache-none', '--disable-async-offload', '--disable-pinned-memory']
    return []


def low_vram_args() -> list[str]:
    """Dynamic VRAM streaming crashed on an 8 GB RTX 5060; use estimate loading there."""
    device = hardware.largest_gpu(local_hardware.nvidia_gpus() or ())
    return ['--disable-dynamic-vram'] if device and device.vram_mb < 10 * 1024 else []


@dataclass
class Running:
    pid: int
    port: int
    started_at: int
    token: str = ''


class Supervisor:
    def __init__(self, installer: Installer, *, vram_headroom_gb: float = 0.8, fast_disk: bool = True,
                 port: int | None = None, extra_args_env: str = "OPENDIRECTOR_LOCAL_H3_ARGS"):
        self.installer = installer
        self.layout: Layout = installer.layout
        self.vram_headroom_gb = vram_headroom_gb
        self.fast_disk = fast_disk
        self.extra_args_env = extra_args_env
        self.port = port or int(os.environ.get('OPENDIRECTOR_LOCAL_H3_PORT') or 18188)
        self._process: subprocess.Popen | None = None
        self._job = None

    @property
    def log_path(self) -> Path:
        return self.layout.logs / 'comfyui.log'

    def running(self) -> Running | None:
        try:
            try:
                value = json.loads(self.layout.runtime_state.read_text(encoding='utf-8-sig'))
                running = Running(int(value['pid']), int(value['port']),
                                  int(value.get('startedAt') or 0), str(value.get('token') or ''))
                if self.healthy(running.port):
                    owner = _pid_on_port(running.port)
                    if owner and owner != running.pid:
                        running = Running(owner, running.port, running.started_at, running.token)
                        self._remember(running)
                    return running
            except (OSError, ValueError, KeyError):
                pass
            if not self.healthy(self.port) or not self._ours(self.port):
                return None
            pid = _pid_on_port(self.port)
            self._remember(Running(pid, self.port, 0))
            return Running(pid, self.port, 0)
        except Exception:
            logger.exception('failed to inspect the local H3 runtime')
            return None

    def _write_auth_node(self) -> None:
        folder = self.layout.source / 'custom_nodes'
        path = folder / 'opendirector_auth.py'
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if not path.is_file() or path.read_text(encoding='utf-8') != _AUTH_NODE:
                path.write_text(_AUTH_NODE, encoding='utf-8')
        except OSError:
            pass

    def _remember(self, running: Running) -> None:
        try:
            self.layout.runtime_state.write_text(json.dumps(
                {'pid': running.pid, 'port': running.port, 'startedAt': running.started_at,
                 'token': running.token}),
                encoding='utf-8')
        except OSError:
            pass

    def _ours(self, port: int) -> bool:
        """Only adopt a listener whose ComfyUI argv points at this local-h3 root."""
        try:
            value = httpx.get(f'http://127.0.0.1:{port}/system_stats', timeout=2).json()
            argv = ' '.join(value.get('system', {}).get('argv') or []).lower()
            root = str(self.layout.root).lower()
            return root in argv and 'comfyui' in argv
        except (httpx.HTTPError, ValueError, AttributeError):
            return False

    def healthy(self, port: int, timeout: float = 2.0) -> bool:
        try:
            response = httpx.get(f'http://127.0.0.1:{port}/system_stats', timeout=timeout)
            return response.status_code == 200 and 'system' in response.json()
        except (httpx.HTTPError, ValueError):
            return False

    def start(self, *, timeout: float = 240.0, cuda_uuid: str | None = None,
              vram_args: tuple[str, ...] | None = None) -> Running:
        if not self.installer.platform_ok:
            raise LocalH3Error('local_h3_platform')
        if not self.installer.status().installed:
            raise LocalH3Error('local_h3_not_installed')
        current = self.running()
        if current and self.healthy(current.port):
            return current
        self.layout.ensure()
        token = secrets.token_urlsafe(32)
        self._write_auth_node()
        port = self.port
        if not _port_available(port):
            if self.healthy(port) and self._ours(port):
                pid = _pid_on_port(port)
                adopted = Running(pid, port, 0)
                self._remember(adopted)
                return adopted
            for candidate in range(port + 1, port + 31):
                if _port_available(candidate):
                    port = candidate
                    self.port = candidate
                    break
            else:
                raise LocalH3Error('local_h3_start', detail=f'no free port near {self.port}')
        args = [
            str(self.layout.python), '-s', str(self.layout.source / 'main.py'),
            '--listen', '127.0.0.1', '--port', str(port), '--disable-auto-launch',
            '--models-directory', str(self.layout.models),
            '--output-directory', str(self.layout.outputs),
            '--input-directory', str(self.layout.inputs),
            '--temp-directory', str(self.layout.temp),
            '--user-directory', str(self.layout.user),
            '--vram-headroom', str(self.vram_headroom_gb),
        ]
        if self.fast_disk:
            args.append('--fast-disk')
        args.extend(low_memory_args())
        args.extend(low_vram_args() if vram_args is None else vram_args)
        args.extend(os.environ.get(self.extra_args_env, '').split())
        environment = {key: value for key, value in os.environ.items()
                       if key not in {'PYTHONHOME', 'PYTHONPATH', 'VIRTUAL_ENV'}}
        environment.update({'PYTHONUNBUFFERED': '1', 'PYTHONIOENCODING': 'utf-8',
                            'OPENDIRECTOR_H3_TOKEN': token})
        if cuda_uuid:
            environment['CUDA_VISIBLE_DEVICES'] = cuda_uuid
        log = self.log_path.open('ab')
        self._process = subprocess.Popen(args, cwd=str(self.layout.source), env=environment,
                                         stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                         creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
        self._job = _guard_child(self._process)
        self._watch_exit(self._process)
        started = int(time.time())
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                raise LocalH3Error('local_h3_start', detail=self.log_tail())
            if self.healthy(port):
                self.layout.runtime_state.write_text(json.dumps(
                    {'pid': self._process.pid, 'port': port, 'startedAt': started,
                     'token': token}), encoding='utf-8')
                return Running(self._process.pid, port, started, token)
            time.sleep(1.0)
        self.stop()
        raise LocalH3Error('local_h3_timeout', seconds=int(timeout))

    def stop(self, *, timeout: float = 30.0) -> bool:
        process = self._process
        if process is not None and process.poll() is None:
            _terminate(process.pid)
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                raise LocalH3Error('local_model_busy') from None
        else:
            current = self.running()
            if current is None:
                return False
            pid = current.pid or _pid_on_port(current.port)
            if not pid:
                raise LocalH3Error('local_model_busy')
            _terminate(pid)
            deadline = time.monotonic() + timeout
            while self.healthy(current.port, timeout=0.5):
                if time.monotonic() >= deadline:
                    raise LocalH3Error('local_model_busy')
                time.sleep(0.5)
        self.layout.runtime_state.unlink(missing_ok=True)
        self._process = None
        return True

    def stop_all(self) -> int:
        """Stop every runtime deployed from this root, including orphans."""
        pending = (self._process is not None or self.layout.runtime_state.exists()
                   or self.running() is not None)
        if not pending:
            return 0
        stopped = 1 if self.stop() else 0
        for pid in self.runtime_pids() or ():
            if pid == os.getpid():
                continue
            _terminate(pid)
            stopped += 1
        self.layout.runtime_state.unlink(missing_ok=True)
        self._process = None
        return stopped

    def require_stopped(self) -> None:
        if self._process is not None and self._process.poll() is None:
            raise LocalH3Error('local_model_busy')
        pids = self.runtime_pids()
        if pids is None or self.running() is not None or any(pid != os.getpid() for pid in pids):
            raise LocalH3Error('local_model_busy')

    def runtime_pids(self) -> list[int] | None:
        """Process ids whose command line points at this root's ComfyUI entry."""
        if os.name != 'nt':
            output = _command_output(['pgrep', '-f', f'{self.layout.root}.*main.py'], timeout=10)
            return [int(value) for value in output.split() if value.isdigit()]
        script = ("$ErrorActionPreference = 'Stop'; $root = $env:OPENDIRECTOR_H3_ROOT; $ids = @("
                  "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
                  "Where-Object { $_.CommandLine -and "
                  "$_.CommandLine.IndexOf($root, [System.StringComparison]::OrdinalIgnoreCase) -ge 0 -and "
                  "$_.CommandLine -like '*main.py*' } | "
                  "Select-Object -ExpandProperty ProcessId); ConvertTo-Json -InputObject $ids -Compress")
        output = _command_output(['powershell', '-NoProfile', '-Command', script], timeout=20,
                                 env={**os.environ, 'OPENDIRECTOR_H3_ROOT': str(self.layout.root)})
        try:
            pids = json.loads(output)
        except json.JSONDecodeError:
            return None
        if not isinstance(pids, list) or not all(type(pid) is int and pid > 0 for pid in pids):
            return None
        return pids

    def _watch_exit(self, process: subprocess.Popen) -> None:
        def watch() -> None:
            code = process.wait()
            try:
                with (self.layout.logs / 'comfyui-exit.log').open('a', encoding='utf-8') as handle:
                    handle.write(f'{time.strftime("%Y-%m-%dT%H:%M:%S")} pid={process.pid} exit={code}\n')
            except OSError:
                pass
        threading.Thread(target=watch, name='h3-exit-watch', daemon=True).start()

    def log_tail(self, lines: int = 12) -> str:
        try:
            content = self.log_path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            return ''
        return ' | '.join(content[-lines:])
