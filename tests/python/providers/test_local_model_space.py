import asyncio
from pathlib import Path
import shutil
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import pytest

from opendirector.domain.providers.local_models import load_catalog
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure import local_inference, local_model_worker


pytestmark = pytest.mark.cpu
GIB = local_inference.GIB


@pytest.mark.parametrize('runtime_gib,weights_gib', [(80, 2), (2, 80)])
@pytest.mark.parametrize('symlink', [False, True])
def test_device_reports_each_destination_filesystem_before_directories_exist(
        tmp_path, monkeypatch, runtime_gib, weights_gib, symlink):
    runtime_mount, weights_mount = tmp_path / 'runtime-volume', tmp_path / 'weights-volume'
    runtime_mount.mkdir()
    weights_mount.mkdir()
    cache_parent = weights_mount
    if symlink:
        cache_parent = tmp_path / 'cache-link'
        cache_parent.symlink_to(weights_mount, target_is_directory=True)
    monkeypatch.setenv('OPENDIRECTOR_LOCAL_MODELS_ROOT', str(runtime_mount / 'app/local-inference'))
    monkeypatch.setenv('HF_HUB_CACHE', str(cache_parent / 'hf/cold/hub'))
    queried = []

    def usage(path):
        queried.append(path)
        return SimpleNamespace(free={runtime_mount: runtime_gib * GIB, weights_mount: weights_gib * GIB}[path])

    monkeypatch.setattr(shutil, 'disk_usage', usage)
    backend = local_inference.LocalInferenceBackend(tmp_path)
    device = backend.device()
    assert device['runtimeFreeBytes'] == runtime_gib * GIB
    assert device['weightsFreeBytes'] == weights_gib * GIB
    assert 'freeBytes' not in device
    assert queried == [runtime_mount, weights_mount]
    assert not backend.runtime.exists() and not backend.cache.exists()


@pytest.mark.skipif(sys.platform != 'darwin', reason='Uses a mounted macOS APFS disk image')
def test_cold_hf_cache_on_independent_mount_checks_the_actual_weight_volume(
        tmp_path, monkeypatch, record_testsuite_property):
    image, mount = tmp_path / 'weights.sparseimage', tmp_path / 'weights-volume'
    mount.mkdir()
    subprocess.run(['hdiutil', 'create', '-size', '2g', '-type', 'SPARSE', '-fs', 'APFS',
                    '-volname', 'OpenDirector-HF-test', '-quiet', str(image)],
                   check=True, capture_output=True, timeout=60)
    attached = False
    try:
        subprocess.run(['hdiutil', 'attach', '-nobrowse', '-mountpoint', str(mount), '-quiet', str(image)],
                       check=True, capture_output=True, timeout=30)
        attached = True
        assert mount.stat().st_dev != tmp_path.stat().st_dev
        monkeypatch.setenv('OPENDIRECTOR_LOCAL_MODELS_ROOT', str(tmp_path / 'app/local-inference'))
        monkeypatch.setenv('HF_HUB_CACHE', str(mount / 'hf/cold/hub'))
        backend = local_inference.LocalInferenceBackend(tmp_path)
        before = backend.device()
        assert before['runtimeFreeBytes'] > 6 * GIB
        assert before['weightsFreeBytes'] < 3 * GIB
        assert not backend.cache.exists()
        record_testsuite_property('hfVolume.runtimeFreeBytes', before['runtimeFreeBytes'])
        record_testsuite_property('hfVolume.weightsFreeBytes', before['weightsFreeBytes'])
        record_testsuite_property('hfVolume.distinctFilesystems', True)
        record_testsuite_property('hfVolume.cacheInitiallyAbsent', True)

        hub, tqdm = ModuleType('huggingface_hub'), ModuleType('tqdm.auto')
        hub.HfApi = lambda: SimpleNamespace(model_info=lambda *args, **kwargs:
            SimpleNamespace(sha='a' * 40, siblings=[SimpleNamespace(size=3 * GIB, rfilename='weights.bin')]))
        hub.try_to_load_from_cache = lambda *args, **kwargs: None

        def forbidden_download(*args, **kwargs):
            pytest.fail('Model bytes were downloaded despite insufficient space on the weight volume')

        hub.snapshot_download = forbidden_download
        tqdm.tqdm = type('Progress', (), {})
        monkeypatch.setitem(sys.modules, 'huggingface_hub', hub)
        monkeypatch.setitem(sys.modules, 'tqdm.auto', tqdm)
        messages = []
        monkeypatch.setattr(local_model_worker, 'emit', lambda **value: messages.append(value))
        with pytest.raises(SystemExit) as error:
            local_model_worker.download('fixture/model', 'a' * 40)
        assert error.value.code == 1
        assert messages[-1] == {'errorCode': 'local_model_disk'}
        assert not list(backend.cache.rglob('*.bin'))
        record_testsuite_property('hfVolume.weightDownloadRejectedBeforePayload', True)

        monkeypatch.setenv('OPENDIRECTOR_LOCAL_MODELS_ROOT', str(mount / 'runtime-manager'))
        monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'main-disk/hub'))
        monkeypatch.delenv('OPENDIRECTOR_OMNI_PYTHON', raising=False)
        runtime_backend = local_inference.LocalInferenceBackend(tmp_path)
        space = runtime_backend.disk_space()
        assert space['runtimeFreeBytes'] < 6 * GIB < space['weightsFreeBytes']
        monkeypatch.setattr(runtime_backend, 'device', lambda: {'supported': True})
        spec = load_catalog()['runtime']
        monkeypatch.setattr(local_inference, 'version', lambda package: spec['uvVersion'])

        async def forbidden_install(*args, **kwargs):
            pytest.fail('Runtime installation started despite insufficient space on its volume')

        monkeypatch.setattr(runtime_backend, '_run', forbidden_install)
        with pytest.raises(ProjectError) as error:
            asyncio.run(runtime_backend.prepare(spec))
        assert error.value.code == 'local_model_disk'
        record_testsuite_property('hfVolume.runtimeInstallRejectedBeforeInstaller', True)
    finally:
        if attached:
            subprocess.run(['hdiutil', 'detach', '-quiet', str(mount)],
                           check=True, capture_output=True, timeout=30)
