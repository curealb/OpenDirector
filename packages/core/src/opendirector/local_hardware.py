"""Read hardware facts on the inference host without loading an engine."""
from __future__ import annotations

import csv
import ctypes
import os
import platform
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, kw_only=True)
class Host:
    system: str
    arch: str
    memory_bytes: int | None


@dataclass(frozen=True, kw_only=True)
class NvidiaGpu:
    uuid: str
    name: str
    vram_mb: int
    driver: str
    used_mb: int | None = None


class MemoryStatus(ctypes.Structure):
    _fields_ = [
        ('length', ctypes.c_ulong), ('memory_load', ctypes.c_ulong),
        ('total_phys', ctypes.c_ulonglong), ('avail_phys', ctypes.c_ulonglong),
        ('total_page_file', ctypes.c_ulonglong), ('avail_page_file', ctypes.c_ulonglong),
        ('total_virtual', ctypes.c_ulonglong), ('avail_virtual', ctypes.c_ulonglong),
        ('avail_extended_virtual', ctypes.c_ulonglong),
    ]


def host() -> Host:
    system = platform.system()
    if system == 'Windows':
        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        has_status = ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        memory = status.total_phys if has_status else None
    elif system == 'Linux':
        try:
            pages = os.sysconf('SC_PHYS_PAGES')
            size = os.sysconf('SC_PAGE_SIZE')
            memory = pages * size if pages > 0 and size > 0 else None
        except (OSError, ValueError):
            memory = None
    elif system == 'Darwin':
        try:
            memory = int(subprocess.check_output(
                ['sysctl', '-n', 'hw.memsize'], timeout=2, stderr=subprocess.DEVNULL))
        except (OSError, ValueError, subprocess.SubprocessError):
            memory = None
    else:
        memory = None
    return Host(system=system, arch=platform.machine(), memory_bytes=memory)


def nvidia_gpus(*, usage: bool = False) -> tuple[NvidiaGpu, ...] | None:
    """None means the probe failed. An empty tuple means no GPUs were reported."""
    fields = 'uuid,name,memory.total,driver_version' + (',memory.used' if usage else '')
    try:
        output = subprocess.run(
            ['nvidia-smi', f'--query-gpu={fields}', '--format=csv,noheader,nounits'],
            capture_output=True, text=True, check=True, timeout=2 if usage else 10)
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return None

    devices = []
    try:
        for row in csv.reader(output.stdout.splitlines(), skipinitialspace=True):
            if not row:
                continue
            used = row.pop().strip() if usage else ''
            uuid, name, memory, driver = (field.strip() for field in row)
            if not uuid or not name or not driver:
                return None
            devices.append(NvidiaGpu(
                uuid=uuid, name=name, vram_mb=int(memory), driver=driver,
                used_mb=int(used) if used.isdecimal() else None,
            ))
    except (ValueError, csv.Error):
        return None
    return tuple(devices)


def existing_parent(path: Path) -> Path:
    path = path.resolve()
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def disk_free_bytes(path: Path) -> int:
    return shutil.disk_usage(existing_parent(path)).free


def unified_memory_used() -> int | None:
    """Estimate resident app + wired + compressed bytes, excluding file cache and swap."""
    try:
        output = subprocess.check_output(['/usr/bin/vm_stat'], timeout=2, stderr=subprocess.DEVNULL, text=True)
        header = re.search(r'page size of (\d+) bytes', output)
        if not header:
            return None
        pages = dict(re.findall(r'^([^:\n]+):\s*(\d+)\.', output, re.MULTILINE))
        return int(header[1]) * sum(int(pages[key]) for key in (
            'Anonymous pages', 'Pages wired down', 'Pages occupied by compressor'))
    except (OSError, subprocess.SubprocessError, UnicodeError, KeyError, ValueError):
        return None


def visible_gpus(devices: tuple[NvidiaGpu, ...]) -> tuple[NvidiaGpu, ...]:
    visible = os.environ.get('CUDA_VISIBLE_DEVICES')
    if visible is None:
        return devices
    allowed = {entry.strip() for entry in visible.split(',')}
    return tuple(gpu for index, gpu in enumerate(devices)
                 if str(index) in allowed or gpu.uuid in allowed)
