import platform
import shutil
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from opendirector import local_hardware
from opendirector.infrastructure.local_inference import LocalInferenceBackend
from opendirector.local_h3 import hardware, supervisor
from opendirector.local_h3.errors import LocalH3Error
from opendirector.local_h3.manager import LocalH3Manager

pytestmark = pytest.mark.cpu


def test_discrete_gpus_keep_their_own_identity_and_memory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    stdout = 'GPU-A, Small, 8151, 580.1\nGPU-B, Large, 24576, 590.2\n'
    query = Mock(return_value=subprocess.CompletedProcess(['nvidia-smi'], 0, stdout))
    monkeypatch.setattr(subprocess, 'run', query)
    host = local_hardware.Host(system='Windows', arch='AMD64', memory_bytes=32 << 30)
    monkeypatch.setattr(local_hardware, 'host', lambda: host)
    assert local_hardware.nvidia_gpus() == (
        local_hardware.NvidiaGpu(uuid='GPU-A', name='Small', vram_mb=8151, driver='580.1'),
        local_hardware.NvidiaGpu(uuid='GPU-B', name='Large', vram_mb=24576, driver='590.2'),
    )
    assert '--query-gpu=uuid,name,memory.total,driver_version' in query.call_args.args[0]
    detected = hardware.checks(['t2v'], tmp_path)['detected']
    assert detected['gpu'] == 'Large'
    assert detected['driver'] == '590.2'
    assert detected['vramMb'] == 24576
    assert supervisor.low_vram_args() == []


@pytest.mark.parametrize('output,expected', [('', ()), ('GPU-A, GPU, N/A, 590', None), ('invalid', None)])
def test_distinguish_empty_inventory_from_invalid_output(
    monkeypatch: pytest.MonkeyPatch, output: str, expected: tuple[local_hardware.NvidiaGpu, ...] | None,
) -> None:
    monkeypatch.setattr(subprocess, 'run', lambda args, **kwargs: subprocess.CompletedProcess(args, 0, output))
    assert local_hardware.nvidia_gpus() == expected


@pytest.mark.parametrize('failure', [FileNotFoundError(), subprocess.TimeoutExpired('probe', 10),
                                     subprocess.CalledProcessError(1, 'probe')])
def test_probe_failures_are_unknown(monkeypatch: pytest.MonkeyPatch, failure: Exception) -> None:
    monkeypatch.setattr(subprocess, 'run', Mock(side_effect=failure))
    assert local_hardware.nvidia_gpus() is None


def test_apple_unified_memory_reaches_device_response(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(local_hardware.platform, 'system', lambda: 'Darwin')
    monkeypatch.setattr(local_hardware.platform, 'machine', lambda: 'arm64')
    monkeypatch.setattr(local_hardware.platform, 'mac_ver', lambda: ('15.0', (), 'arm64'))
    monkeypatch.setattr(subprocess, 'check_output', lambda *args, **kwargs: b'34359738368\n')
    device = LocalInferenceBackend(tmp_path).device()
    assert device['memoryBytes'] == 32 << 30
    assert device['arch'] == 'arm64'
    assert device['platform'] == 'Darwin'


@pytest.mark.parametrize('has_install_dir', [True, False])
def test_h3_checks_the_install_volume(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, has_install_dir: bool) -> None:
    volume = tmp_path / 'volume'
    volume.mkdir()
    target = volume / 'new' / 'models'
    if has_install_dir:
        target.mkdir(parents=True)
    disk_usage = Mock(wraps=shutil.disk_usage)
    monkeypatch.setattr(shutil, 'disk_usage', disk_usage)
    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda: ())
    report = LocalH3Manager(target).hardware(['t2v'])
    disk_usage.assert_called_once_with((target if has_install_dir else volume).resolve())
    assert report['detected']['diskFreeBytes'] > 0
    assert target.exists() is has_install_dir


def test_windows_arm_does_not_pass_x64_check(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    host = local_hardware.Host(system='Windows', arch='ARM64', memory_bytes=32 << 30)
    monkeypatch.setattr(local_hardware, 'host', lambda: host)
    monkeypatch.setattr(local_hardware, 'nvidia_gpus', lambda: ())
    rows = hardware.checks(['t2v'], tmp_path)['checks']
    os_check = next(row for row in rows if row['id'] == 'os')
    assert not os_check['ok']
    assert os_check['detected'] == 'Windows ARM64'


@pytest.mark.parametrize('arch, supported', [('AMD64', True), ('x86_64', True), ('ARM64', False)])
def test_h3_install_and_start_require_windows_x64(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, arch: str, supported: bool,
) -> None:
    monkeypatch.setattr(platform, 'system', lambda: 'Windows')
    monkeypatch.setattr(platform, 'machine', lambda: arch)
    root = tmp_path / 'h3'
    manager = LocalH3Manager(root)
    assert manager.installer.status().platform_ok is supported
    with pytest.raises(LocalH3Error) as install:
        manager.installer.install(accept_license=False)
    assert install.value.code == ('local_h3_license' if supported else 'local_h3_platform')
    with pytest.raises(LocalH3Error) as start:
        manager.start()
    assert start.value.code == ('local_h3_not_installed' if supported else 'local_h3_platform')
    assert not root.exists()
