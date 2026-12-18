import pytest

from opendirector.infrastructure.local_model_worker import DownloadProgress


pytestmark = pytest.mark.cpu


def test_cached_and_reconstructed_bytes_are_separate_from_network_rate():
    now = [0.0]
    progress = DownloadProgress({'main': (1000, 400), 'codec': (500, 0)}, clock=lambda: now[0])
    assert progress.snapshot()['completedBytes'] == 400
    assert progress.snapshot()['bytesPerSecond'] is None
    progress.update('main', 'reconstruct', 100)
    now[0] = 2
    assert progress.snapshot()['bytesPerSecond'] == 0
    progress.update('main', 'transfer', 50)
    now[0] = 3
    value = progress.snapshot()
    assert value['completedBytes'] == 500 and value['totalBytes'] == 1500
    assert value['bytesPerSecond'] == pytest.approx(16.7)
    progress.select('codec', 'downloading_dependency')
    progress.update('codec', 'reconstruct', 300)
    progress.update('codec', 'transfer', 150)
    now[0] = 4
    value = progress.snapshot()
    assert value['completedBytes'] == 800 and value['artifact'] == 'codec'
    assert value['bytesPerSecond'] == 50
    now[0] = 12
    assert progress.snapshot()['bytesPerSecond'] == 0
    progress.finish('main')
    progress.finish('codec')
    assert progress.snapshot()['completedBytes'] == 1500


def test_parallel_reconstruction_cannot_exceed_the_artifact_size():
    progress = DownloadProgress({'main': (1000, 200)})
    progress.update('main', 'reconstruct', 1200)
    assert progress.snapshot()['completedBytes'] == 1000
    progress.update('main', 'reconstruct', 500)
    assert progress.snapshot()['completedBytes'] == 1000
