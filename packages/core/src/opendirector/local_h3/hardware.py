"""Hardware probe and requirement checks for the local H3 runtime."""
from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterable
from pathlib import Path

from opendirector import local_hardware
from opendirector.local_h3 import catalog, modelscope
from opendirector.local_h3.errors import LocalH3Error

MIN_VRAM_MB = 8 * 1024
RECOMMENDED_VRAM_MB = 16 * 1024
MIN_RAM_BYTES = 30 * 1024 ** 3
RECOMMENDED_RAM_BYTES = 64 * 1024 ** 3
MIN_DRIVER_MAJOR = 580
GIB = 1024 ** 3


def largest_gpu(devices: tuple[local_hardware.NvidiaGpu, ...]) -> local_hardware.NvidiaGpu | None:
    return max(devices, key=lambda device: device.vram_mb, default=None)


def _gib(value: int) -> str:
    return f'{value / GIB:.1f} GiB'


def _driver_major(version: str) -> int:
    try:
        return int(version.split('.')[0])
    except (ValueError, IndexError):
        return 0


def weight_path(root: Path, models: Path, item: catalog.Artifact) -> Path:
    primary = models / item.path
    if primary.exists():
        return primary
    existing = root / 'models' / item.path
    return existing if existing.is_file() and existing.stat().st_size == item.size else primary


def _same_volume(root: Path, models: Path) -> bool:
    return local_hardware.existing_parent(root).stat().st_dev == local_hardware.existing_parent(models).stat().st_dev


def application_data_dir() -> Path:
    local = os.environ.get('LOCALAPPDATA')
    return (Path(local) if local else Path.home() / '.local' / 'share') / 'OpenDirector'


def verified_weights_path() -> Path:
    return application_data_dir() / 'verified-weights.json'


def _load_verified_weights() -> dict[str, object]:
    try:
        value = json.loads(verified_weights_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    files = value.get('files') if isinstance(value, dict) else None
    return files if isinstance(files, dict) else {}


def _save_verified_weights(files: dict[str, object]) -> None:
    path = verified_weights_path()
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent,
                                         prefix=path.name + '.', suffix='.tmp', delete=False) as handle:
            temporary = Path(handle.name)
            json.dump({'version': 1, 'files': files}, handle, ensure_ascii=False, sort_keys=True)
        os.replace(temporary, path)
    except OSError:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _weight_record(path: Path, stat: os.stat_result, item: catalog.Artifact,
                   verified: bool) -> tuple[str, dict[str, object]]:
    resolved = str(path.resolve())
    return resolved, {'path': resolved, 'size': stat.st_size,
                      'mtime_ns': stat.st_mtime_ns, 'sha256': item.sha256,
                      'verified': verified}


def _credential_state(entry: object, resolved: str, stat: os.stat_result,
                      item: catalog.Artifact) -> bool | None:
    if not isinstance(entry, dict):
        return None
    verified = entry.get('verified')
    if type(verified) is not bool:
        return None
    if entry.get('sha256') != item.sha256:
        return None
    if entry.get('path') not in (None, resolved):
        return None
    try:
        size = int(entry.get('size'))
        mtime_ns = int(entry.get('mtime_ns'))
    except (TypeError, ValueError):
        return None
    if size != item.size or stat.st_size != item.size or mtime_ns != stat.st_mtime_ns:
        return None
    return verified


def remember_verified_weight(path: Path, item: catalog.Artifact) -> None:
    try:
        stat = path.stat()
    except OSError:
        return
    if not path.is_file() or stat.st_size != item.size:
        return
    resolved, record = _weight_record(path, stat, item, True)
    files = _load_verified_weights()
    files[resolved] = record
    _save_verified_weights(files)


def _record_verification(records: dict[str, object], path: Path, stat: os.stat_result,
                         item: catalog.Artifact, present: bool) -> bool:
    resolved, record = _weight_record(path, stat, item, present)
    if records.get(resolved) == record:
        return False
    records[resolved] = record
    return True


def _weight_usage(root: Path, models: Path, files: Iterable[catalog.Artifact],
                  *, verify: bool = False) -> list[dict[str, object]]:
    rows = []
    records = _load_verified_weights()
    changed = False
    for item in files:
        path = weight_path(root, models, item)
        present = False
        try:
            stat = path.stat()
        except OSError:
            stat = None
        same_size = stat is not None and path.is_file() and stat.st_size == item.size
        if verify:
            if same_size:
                present = modelscope.verify(path, item.size, item.sha256)
                try:
                    current = path.stat()
                except OSError:
                    current = None
                if (current is not None and path.is_file() and current.st_size == item.size
                        and current.st_mtime_ns == stat.st_mtime_ns):
                    changed = _record_verification(records, path, current, item, present) or changed
        elif same_size:
            resolved = str(path.resolve())
            state = _credential_state(records.get(resolved), resolved, stat, item)
            if state is not None:
                present = state
            else:
                present = modelscope.verify(path, item.size, item.sha256)
                try:
                    current = path.stat()
                except OSError:
                    current = None
                if (current is not None and path.is_file() and current.st_size == item.size
                        and current.st_mtime_ns == stat.st_mtime_ns):
                    changed = _record_verification(records, path, current, item, present) or changed
        if present:
            rows.append({'artifact': item, 'path': path, 'location':
                         'models' if path == models / item.path else 'root',
                         'remaining': 0, 'cached': item.size, 'verified': True})
        else:
            remaining = modelscope.remaining_bytes(models / item.path, item.size, item.sha256)
            rows.append({'artifact': item, 'path': models / item.path, 'location': 'models',
                         'remaining': remaining, 'cached': item.size - remaining, 'verified': False})
    if changed:
        _save_verified_weights(records)
    return rows


def volume_label(path: Path) -> str:
    return path.resolve().anchor


def _directory_size(path: Path) -> int:
    total = 0
    try:
        if path.is_dir():
            for entry in path.rglob('*'):
                if entry.is_file():
                    total += entry.stat().st_size
    except OSError:
        pass
    return total


def runtime_space(root: Path, runtime_ready: bool) -> dict[str, object]:
    runtime_dir = root / 'runtime'
    if runtime_ready:
        occupied = _directory_size(runtime_dir / f'portable-{catalog.COMFYUI_VERSION}')
        return {'ready': True, 'state': 'ready', 'cachedBytes': occupied,
                'remainingDownloadBytes': 0, 'reserveBytes': 0, 'longTermBytes': occupied}
    package_cached = 0
    remaining_download = 0
    for item in catalog.RUNTIME_ARTIFACTS:
        target = runtime_dir / item.filename
        if modelscope.verify(target, item.size, item.sha256):
            cached = item.size
            remaining = 0
        else:
            remaining = modelscope.remaining_bytes(target, item.size, item.sha256)
            cached = max(0, item.size - remaining)
        package_cached += cached
        remaining_download += remaining
    state = 'partial' if package_cached > 0 else 'missing'
    return {'ready': False, 'state': state, 'cachedBytes': package_cached,
            'remainingDownloadBytes': remaining_download,
            'reserveBytes': max(0, catalog.EXTRA_BYTES - package_cached),
            'longTermBytes': catalog.EXTRA_BYTES}


def _volume_requirements(root: Path, models: Path, runtime_ready: bool, *,
                         runtime_cached: int, weights: int) -> list[tuple[Path, int, int, int]]:
    runtime = 0 if runtime_ready else max(0, catalog.EXTRA_BYTES - max(0, runtime_cached))
    runtime_free = local_hardware.disk_free_bytes(root)
    if _same_volume(root, models):
        return [(root, runtime_free, runtime, weights)]
    return [(root, runtime_free, runtime, 0), (models, local_hardware.disk_free_bytes(models), 0, weights)]


def space_requirements(root: Path, models: Path, files: Iterable[catalog.Artifact],
                       runtime_ready: bool, *, verify: bool = False,
                       runtime_cached: int = 0) -> list[tuple[Path, int, int, int]]:
    weights = sum(int(row['remaining']) for row in _weight_usage(root, models, files, verify=verify))
    return _volume_requirements(root, models, runtime_ready, runtime_cached=runtime_cached,
                                weights=weights)


def installation_space(root: Path, models: Path, files: Iterable[catalog.Artifact],
                       runtime_ready: bool, *, verify: bool = False,
                       runtime_cached: int = 0) -> tuple[Path, int, int]:
    volumes = space_requirements(root, models, files, runtime_ready, verify=verify,
                                 runtime_cached=runtime_cached)
    return min(((path, free, runtime + weights) for path, free, runtime, weights in volumes),
               key=lambda entry: entry[1] - entry[2])


def _unique_artifacts(files: Iterable[catalog.Artifact]) -> tuple[catalog.Artifact, ...]:
    seen, unique = set(), []
    for item in files:
        if item.path in seen:
            continue
        seen.add(item.path)
        unique.append(item)
    return tuple(unique)


def artifact_space_plan(root: Path, models: Path, selected: Iterable[catalog.Artifact], *,
                        retained: Iterable[catalog.Artifact] | None = None,
                        runtime_ready: bool = False, verify: bool = False,
                        capabilities: Iterable[str] = (),
                        installed_capabilities: Iterable[str] = ()) -> dict[str, object]:
    selected_files = _unique_artifacts(selected)
    retained_files = _unique_artifacts(
        (*selected_files, *(selected_files if retained is None else retained)))
    usage_rows = _weight_usage(root, models, retained_files, verify=verify)
    usage = {row['artifact'].path: row for row in usage_rows}
    runtime = runtime_space(root, runtime_ready)
    runtime_cached = int(runtime['cachedBytes'])
    has_selection = bool(selected_files)
    if has_selection:
        selected_remaining = sum(int(usage[item.path]['remaining']) for item in selected_files)
        requirements = _volume_requirements(root, models, runtime_ready,
                                            runtime_cached=runtime_cached, weights=selected_remaining)
    else:
        requirements = _volume_requirements(root, models, True, runtime_cached=0, weights=0)
    volumes = [{
        'volume': volume_label(path),
        'freeBytes': free,
        'newDownloadBytes': 0,
        'longTermBytes': 0,
        'installPeakBytes': runtime_needed + weights_remaining if has_selection else 0,
        'cachedBytes': 0,
        'deficitBytes': 0,
    } for path, free, runtime_needed, weights_remaining in requirements]
    root_index = next((index for index, (path, *_rest) in enumerate(requirements) if path == root), 0)
    models_index = next((index for index, (path, *_rest) in enumerate(requirements) if path == models),
                        root_index)
    for item in selected_files:
        row = usage[item.path]
        index = models_index if row['location'] == 'models' else root_index
        volumes[index]['cachedBytes'] += int(row['cached'])
        volumes[index]['newDownloadBytes'] += int(row['remaining'])
    if has_selection:
        volumes[root_index]['newDownloadBytes'] += int(runtime['remainingDownloadBytes'])
    if retained_files:
        for item in retained_files:
            row = usage[item.path]
            index = models_index if row['location'] == 'models' else root_index
            volumes[index]['longTermBytes'] += item.size
        volumes[root_index]['cachedBytes'] += runtime_cached
        volumes[root_index]['longTermBytes'] += int(runtime['longTermBytes'])
    for row in volumes:
        row['deficitBytes'] = max(0, row['installPeakBytes'] - row['freeBytes'])
    totals = {
        field: sum(int(row[field]) for row in volumes)
        for field in ('newDownloadBytes', 'longTermBytes', 'installPeakBytes', 'cachedBytes', 'deficitBytes')
    }
    return {
        'capabilities': list(capabilities),
        'installedCapabilities': list(installed_capabilities),
        'verifiedArtifacts': [row['artifact'].path for row in usage_rows if row['verified']],
        'runtime': runtime,
        'volumes': volumes,
        'totals': totals,
        'ok': all(row['deficitBytes'] == 0 for row in volumes),
    }


def space_plan(root: Path, models: Path, capabilities=None, *, runtime_ready: bool = False,
               installed: Iterable[str] = (), verify: bool = False) -> dict[str, object]:
    selected_ids = catalog.selected_capabilities(capabilities)
    installed_ids = catalog.selected_capabilities(tuple(installed))
    retained_ids = tuple(dict.fromkeys((*selected_ids, *installed_ids)))
    return artifact_space_plan(
        root, models, catalog.artifacts_for(selected_ids),
        retained=catalog.artifacts_for(retained_ids), runtime_ready=runtime_ready,
        verify=verify, capabilities=selected_ids, installed_capabilities=installed_ids)


def require_space(target: Path, free: int, needed: int) -> None:
    if free < needed:
        raise LocalH3Error('local_h3_space', needed=f'{needed / GIB:.2f}',
                           volume=volume_label(target), freeBytes=free, requiredBytes=needed)


def checks(capabilities: list[str] | tuple[str, ...] | None, root: Path,
           models: Path | None = None, *, runtime_ready: bool = False,
           installed: Iterable[str] = (), verify: bool = False) -> dict[str, object]:
    """Detected values plus pass/fail rows for the selected capabilities."""
    devices = local_hardware.nvidia_gpus()
    detected_gpu = largest_gpu(devices or ())
    host = local_hardware.host()
    is_windows_x64 = catalog.supported_host(host.system, host.arch)
    ram = host.memory_bytes or 0
    models_path = models or root
    try:
        plan = space_plan(root, models_path, capabilities, runtime_ready=runtime_ready,
                          installed=installed, verify=verify)
    except OSError:
        selected_ids = catalog.selected_capabilities(capabilities)
        installed_ids = catalog.selected_capabilities(tuple(installed))
        retained_ids = tuple(dict.fromkeys((*selected_ids, *installed_ids)))
        selected_files = catalog.artifacts_for(selected_ids)
        retained_files = catalog.artifacts_for(retained_ids)
        selected_weights = sum(item.size for item in selected_files)
        retained_weights = sum(item.size for item in retained_files)
        runtime = runtime_space(root, runtime_ready)
        has_selection = bool(selected_files)
        new_download = selected_weights + (
            int(runtime['remainingDownloadBytes']) if has_selection else 0)
        runtime_reserve = (0 if runtime_ready or not has_selection
                           else max(0, catalog.EXTRA_BYTES - int(runtime['cachedBytes'])))
        install_peak = selected_weights + runtime_reserve
        long_term = retained_weights + (int(runtime['longTermBytes']) if retained_files else 0)
        cached = int(runtime['cachedBytes']) if retained_files else 0
        free = 0
        plan = {
            'capabilities': list(selected_ids),
            'installedCapabilities': list(installed_ids),
            'verifiedArtifacts': [],
            'runtime': runtime,
            'volumes': [{'volume': volume_label(root), 'freeBytes': 0,
                         'newDownloadBytes': new_download, 'longTermBytes': long_term,
                         'installPeakBytes': install_peak, 'cachedBytes': cached,
                         'deficitBytes': install_peak}],
            'totals': {'newDownloadBytes': new_download, 'longTermBytes': long_term,
                       'installPeakBytes': install_peak, 'cachedBytes': cached,
                       'deficitBytes': install_peak},
            'ok': False,
        }
    volumes = plan['volumes']
    if volumes:
        worst = min(volumes, key=lambda row: row['freeBytes'] - row['installPeakBytes'])
        free = int(worst['freeBytes'])
        needed = int(worst['installPeakBytes'])
        disk_ok = all(row['deficitBytes'] == 0 for row in volumes)
    else:
        free = needed = 0
        disk_ok = True
    rows = [
        {'id': 'os', 'ok': is_windows_x64,
         'detected': 'Windows x64' if is_windows_x64 else f'{host.system} {host.arch}',
         'required': 'Windows x64'},
        {'id': 'gpu', 'ok': detected_gpu is not None,
         'detected': detected_gpu.name if detected_gpu else '未检测到',
         'required': 'NVIDIA GeForce（驱动 ≥ 580）'},
        {'id': 'vram', 'ok': bool(detected_gpu and round(detected_gpu.vram_mb / 1024) >= 8),
         'detected': f'{detected_gpu.vram_mb / 1024:.0f} GiB' if detected_gpu else '未知',
         'required': '≥ 8 GiB（推荐 16 GiB）'},
        {'id': 'ram', 'ok': ram >= MIN_RAM_BYTES,
         'detected': f'{ram / GIB:.1f} GiB' if ram else '未知',
         'required': '≥ 30 GiB（推荐 64 GiB）'},
        {'id': 'disk', 'ok': disk_ok,
         'detected': _gib(free) if free else '未知',
         'required': f'≥ {_gib(needed)}'},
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
        'space': plan,
    }
