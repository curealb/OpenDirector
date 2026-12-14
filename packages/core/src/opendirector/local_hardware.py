"""Read hardware facts on the inference host without loading an engine."""
from __future__ import annotations

import csv
import ctypes
import platform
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
    elif system == 'Darwin':
        try:
            memory = int(subprocess.check_output(
                ['sysctl', '-n', 'hw.memsize'], timeout=2, stderr=subprocess.DEVNULL))
        except (OSError, ValueError, subprocess.SubprocessError):
            memory = None
    else:
        memory = None
    return Host(system=system, arch=platform.machine(), memory_bytes=memory)


def nvidia_gpus() -> tuple[NvidiaGpu, ...] | None:
    """None means the probe failed. An empty tuple means no GPUs were reported."""
    try:
        output = subprocess.run(
            ['nvidia-smi', '--query-gpu=uuid,name,memory.total,driver_version', '--format=csv,noheader,nounits'],
            capture_output=True, text=True, check=True, timeout=10)
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return None

    devices = []
    try:
        for row in csv.reader(output.stdout.splitlines(), skipinitialspace=True):
            if not row:
                continue
            uuid, name, memory, driver = (field.strip() for field in row)
            if not uuid or not name or not driver:
                return None
            devices.append(NvidiaGpu(uuid=uuid, name=name, vram_mb=int(memory), driver=driver))
    except (ValueError, csv.Error):
        return None
    return tuple(devices)


def disk_free_bytes(path: Path) -> int:
    path = path.resolve()
    while not path.exists() and path != path.parent:
        path = path.parent
    return shutil.disk_usage(path).free
