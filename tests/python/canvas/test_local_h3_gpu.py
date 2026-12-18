"""Real local H3 generation through the provider adapter (opt-in, GPU)."""
import asyncio
import os

import pytest

pytestmark = [pytest.mark.cpu,
              pytest.mark.skipif(os.environ.get('OPENDIRECTOR_LOCAL_H3_E2E') != '1',
                                 reason='requires an installed local H3 runtime and weights')]


def test_adapter_generates_real_video():
    from opendirector.integrations.providers import GenerationProviders
    from opendirector.local_h3.manager import LocalH3Manager

    manager = LocalH3Manager()
    if not manager.status()['installed']:
        pytest.skip('local H3 runtime is not installed')
    config = {'id': 'local-h3', 'kind': 'video', 'protocol': 'comfyui',
              'url': 'http://127.0.0.1:18188', 'modelId': 'minimax-h3-lite', 'apiKey': '',
              'connectionType': 'self_hosted', 'authMode': 'none', 'videoAdapter': 'auto'}
    task = {'id': 'adapter-e2e', 'projectId': 'project', 'nodeId': 'node', 'kind': 'video',
            'status': 'running', 'prompt': 'A red fox in fresh snow', 'referenceIds': [],
            'referenceRoles': [], 'videoMode': 'first_frame', 'protocol': 'comfyui',
            'parameters': {'size': '640x384', 'duration': 2, 'turbo': True, 'steps': 1}}

    async def generate():
        submitted = []

        async def on_submitted(value):
            submitted.append(value)

        artifacts = await GenerationProviders(None).generate_all(config, task, on_submitted)
        return artifacts, submitted

    artifacts, submitted = asyncio.run(generate())
    assert artifacts[0].suffix == 'mp4'
    assert artifacts[0].data[4:8] == b'ftyp'
    assert submitted and submitted[0]
