"""Isolated OpenDev / NextLabs browser fixture using the actual adapter and mocked HTTP."""
import argparse
from io import BytesIO
import json
from pathlib import Path
import subprocess
import tempfile
from uuid import uuid4

from fastapi.responses import Response
import httpx
from PIL import Image
import uvicorn

from opendirector.application.creation import creation_generation
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.integrations.providers import GenerationProviders
from opendirector_api.main import create_app


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--port', type=int, default=8507)
parser.add_argument('--root', type=Path)
args = parser.parse_args()
root = (args.root or Path(tempfile.mkdtemp(prefix='opendirector-nextlabs-'))).resolve()
if root.parent != Path(tempfile.gettempdir()).resolve() or not root.name.startswith('opendirector-nextlabs-'):
    parser.error('Use an opendirector-nextlabs-* directory directly under the system temp directory')


def ffmpeg(*arguments):
    return subprocess.run(['ffmpeg', '-v', 'error', *arguments, 'pipe:1'], check=True, capture_output=True).stdout


video = ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=320x180:r=24', '-t', '4', '-c:v', 'libx264', '-threads', '1',
               '-pix_fmt', 'yuv420p', '-movflags', 'frag_keyframe+empty_moov', '-f', 'mp4')
image = BytesIO()
Image.new('RGB', (320, 180), '#516a8e').save(image, 'PNG')
calls, jobs = [], {}


def cloud(request):
    path = request.url.path
    if request.url.host == '93.184.216.34':
        assert 'authorization' not in request.headers
        if request.method == 'PUT':
            assert request.content == image.getvalue()
            assert request.headers['if-none-match'] == '*'
        calls.append(dict(method=request.method, path=path, size=len(request.content)))
        return httpx.Response(200, content=video if request.method == 'GET' else b'')
    if request.url.host == 'labs.openai-next.com':
        assert request.headers['authorization'] == 'Bearer nlab_fixture_upload'
        if path == '/v1/uploads':
            identity = str(uuid4())
            body = json.loads(request.content)
            assert body == dict(purpose='reference', mimeType='image/png', bytes=len(image.getvalue()))
            jobs[identity] = dict(id=identity, url=f'https://93.184.216.34/input/{identity}',
                purpose='reference', mimeType='image/png', bytes=len(image.getvalue()), status='ready', createdAt='2026-12-04T00:00:00Z')
            return httpx.Response(201, json=dict(id=identity, url=jobs[identity]['url'], upload=dict(
                method='PUT', url=f'https://93.184.216.34/upload/{identity}', expiresIn=300,
                headers={'Content-Type': 'image/png', 'If-None-Match': '*'})))
        assert path.endswith('/complete')
        return httpx.Response(200, json=jobs[path.split('/')[-2]])
    assert request.url.host == 'api.openai-next.com'
    assert request.headers['authorization'] == 'Bearer fixture-model-key'
    if request.method == 'POST':
        payload = json.loads(request.content)
        assert payload['parts'][0]['type'] == 'text'
        if len(payload['parts']) > 1:
            assert payload['parts'][1]['type'] == 'reference_image'
        identity = str(uuid4())
        calls.append(dict(method='POST', path=path, key=identity, payload=payload))
        return httpx.Response(200, json={'id': identity})
    return httpx.Response(200, json=dict(id=path.rsplit('/', 1)[-1], status='succeeded',
                                       output={'videoUrl': 'https://93.184.216.34/result.mp4'}))


class FixtureGeneration(GenerationProviders):
    def __init__(self, store):
        super().__init__(store, httpx.MockTransport(cloud), poll_interval=.01)

    def validate(self, kind, config):
        if config.get('protocol') != 'opendev_magi':
            raise ProjectError('This isolated fixture only supports MAGI-2')
        super().validate(kind, config)


creation_generation.GenerationProviders = FixtureGeneration
app = create_app(LocalProjects(root))


@app.get('/api/magi2-test-health')
async def health():
    return dict(isolated=True, provider='nextlabs-mock-http', calls=calls)


@app.get('/api/magi2-test-media/{name}')
async def media(name: str):
    data, mime = {'image.png': (image.getvalue(), 'image/png')}[name]
    return Response(data, media_type=mime)


print(f'Isolated OpenDev / NextLabs browser fixture root: {root}', flush=True)
uvicorn.run(app, host='127.0.0.1', port=args.port)
