"""Hardware probe and requirement checks for the local H3 runtime."""
from __future__ import annotations

from pathlib import Path

from opendirector import local_hardware
from opendirector.local_h3 import catalog

MIN_VRAM_MB = 8 * 1024
RECOMMENDED_VRAM_MB = 16 * 1024
MIN_RAM_BYTES = 30 * 1024 ** 3
RECOMMENDED_RAM_BYTES = 64 * 1024 ** 3
MIN_DRIVER_MAJOR = 580


def largest_gpu(devices: tuple[local_hardware.NvidiaGpu, ...]) -> local_hardware.NvidiaGpu | None:
    return max(devices, key=lambda device: device.vram_mb, default=None)


def _gb(value: int) -> str:
    return f'{value / 1024 ** 3:.0f} GB'


def _driver_major(version: str) -> int:
    try:
        return int(version.split('.')[0])
    except (ValueError, IndexError):
        return 0


def installation_space(root: Path, models: Path, total: int) -> tuple[int, int]:
    """Return free and required bytes for the limiting volume."""
    runtime_free = local_hardware.disk_free_bytes(root)
    if local_hardware.existing_parent(root).stat().st_dev == local_hardware.existing_parent(models).stat().st_dev:
        return runtime_free, total
    return min(((runtime_free, catalog.EXTRA_BYTES),
                (local_hardware.disk_free_bytes(models), total - catalog.EXTRA_BYTES)),
               key=lambda pair: pair[0] - pair[1])


def checks(capabilities: list[str] | tuple[str, ...] | None, root: Path,
           models: Path | None = None) -> dict[str, object]:
    """Detected values plus pass/fail rows for the selected capabilities."""
    devices = local_hardware.nvidia_gpus()
    detected_gpu = largest_gpu(devices or ())
    host = local_hardware.host()
    is_windows_x64 = catalog.supported_host(host.system, host.arch)
    ram = host.memory_bytes or 0
    needed = catalog.install_bytes(capabilities)
    try:
        free, needed = installation_space(root, models or root, needed)
    except OSError:
        free = 0
    rows = [
        {'id': 'os', 'ok': is_windows_x64,
         'detected': 'Windows x64' if is_windows_x64 else f'{host.system} {host.arch}',
         'required': 'Windows x64'},
        {'id': 'gpu', 'ok': detected_gpu is not None,
         'detected': detected_gpu.name if detected_gpu else '未检测到',
         'required': 'NVIDIA GeForce（驱动 ≥ 580）'},
        {'id': 'vram', 'ok': bool(detected_gpu and round(detected_gpu.vram_mb / 1024) >= 8),
         'detected': f'{detected_gpu.vram_mb / 1024:.0f} GB' if detected_gpu else '未知',
         'required': '≥ 8 GB（推荐 16 GB）'},
        {'id': 'ram', 'ok': ram >= MIN_RAM_BYTES,
         'detected': f'{ram / 1024 ** 3:.1f} GB' if ram else '未知',
         'required': '≥ 30 GB（推荐 64 GB）'},
        {'id': 'disk', 'ok': free >= needed,
         'detected': _gb(free) if free else '未知',
         'required': f'≥ {_gb(needed)}'},
        {'id': 'driver', 'ok': bool(detected_gpu and _driver_major(detected_gpu.driver) >= MIN_DRIVER_MAJOR),
         'detected': detected_gpu.driver if detected_gpu else '未知',
         'required': f'≥ {MIN_DRIVER_MAJOR}'},
    ]
    return {
        'ok': all(row['ok'] for row in rows),
        'gpuProbe': 'unknown' if devices is None else 'available' if devices else 'empty',
        'detected': {'gpu': detected_gpu.name if detected_gpu else None,
                     'vramMb': detected_gpu.vram_mb if detected_gpu else None,
                     'driver': detected_gpu.driver if detected_gpu else None,
                     'ramBytes': ram, 'diskFreeBytes': free},
        'required': {'vramMb': MIN_VRAM_MB, 'recommendedVramMb': RECOMMENDED_VRAM_MB,
                     'ramBytes': MIN_RAM_BYTES, 'recommendedRamBytes': RECOMMENDED_RAM_BYTES,
                     'driverMajor': MIN_DRIVER_MAJOR, 'diskBytes': needed},
        'checks': rows,
    }
