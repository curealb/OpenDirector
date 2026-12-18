"""NextLabs ticket, storage and completion boundaries use distinct credentials."""
import json
from uuid import uuid4

import httpx
import pytest

from opendirector.domain.generation import GenerationError
from opendirector.infrastructure.generation_results import GenerationResults
from opendirector.integrations.nextlabs_upload import upload_reference

pytestmark = pytest.mark.cpu


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.mark.anyio
@pytest.mark.parametrize('fault', ['private_host', 'credential_header', 'wrong_type', 'completion_failed', 'quota'])
async def test_reject_unsafe_or_unconfirmed_upload_without_repeating(tmp_path, fault):
    cache = GenerationResults(tmp_path, str(uuid4()))
    record = {'key': 'task', 'uploads': {}}
    identity = str(uuid4())
    calls = []
    def wire(request):
        calls.append((request.method, request.url.path))
        if request.method == 'PUT':
            assert 'authorization' not in request.headers
            return httpx.Response(200)
        if request.url.path.endswith('/complete'):
            return httpx.Response(200, json={'id': identity, 'status': 'pending'})
        if fault == 'quota':
            return httpx.Response(429, json={'error': {'code': 'upload_quota', 'message': 'Daily upload limit'}})
        headers = {'Content-Type': 'image/png', 'If-None-Match': '*'}
        if fault == 'credential_header': headers['Authorization'] = 'Bearer attacker'
        if fault == 'wrong_type': headers['Content-Type'] = 'image/jpeg'
        return httpx.Response(201, json={'id': identity, 'url': 'https://93.184.216.34/image.png', 'upload': {
            'method': 'PUT', 'url': 'https://127.0.0.1/upload' if fault == 'private_host' else 'https://93.184.216.34/upload',
            'headers': headers, 'expiresIn': 300}})
    transport = httpx.MockTransport(wire)
    config = {'nextLabsToken': 'nlab_fixture', 'apiKey': 'model-secret', 'proxyMode': 'direct'}
    with pytest.raises(GenerationError):
        await upload_reference(config, b'fixture-bytes', 'image/png', transport=transport,
                               cache=cache, record=record, asset_id='image')
    count = len(calls)
    with pytest.raises(GenerationError):
        await upload_reference(config, b'fixture-bytes', 'image/png', transport=transport,
                               cache=cache, record=cache.submission(), asset_id='image')
    assert len(calls) == count
    assert sum(method == 'PUT' for method, _ in calls) == (1 if fault == 'completion_failed' else 0)
    assert 'model-secret' not in json.dumps(cache.submission())
    assert 'nlab_fixture' not in json.dumps(cache.submission())
