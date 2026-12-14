"""NextLabs reference uploads; model credentials never reach the upload service."""
import asyncio
import hashlib
import json
from uuid import UUID

import httpx

from opendirector.domain.providers.opendev_magi import public_https_url
from opendirector.integrations.generation_errors import checked, protocol_failure, transport_failure
from opendirector.integrations.http_settings import MODEL_HTTP_HOOKS, public_target, trust_environment
from opendirector.integrations.volcengine import bounded


BASE = 'https://labs.openai-next.com'


async def upload_reference(config, data, mime, *, transport, cache, record, asset_id):
    token = config.get('nextLabsToken')
    if not token or cache is None:
        raise protocol_failure('prepare')
    secrets = (token, config.get('apiKey', ''))
    fingerprint = hashlib.sha256(data).hexdigest()
    uploads = record.setdefault('uploads', {})
    saved = uploads.get(asset_id)
    if saved:
        if saved.get('fingerprint') != fingerprint or saved.get('mimeType') != mime:
            raise protocol_failure('prepare')
        if saved.get('status') == 'ready' and public_https_url(saved.get('url')):
            return saved['url']
        raise protocol_failure('prepare')
    uploads[asset_id] = {'fingerprint': fingerprint, 'mimeType': mime, 'status': 'requesting'}
    await asyncio.to_thread(cache.save_submission, record)
    async with httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=transport,
            trust_env=trust_environment(BASE, config=config), timeout=httpx.Timeout(240, connect=15),
            follow_redirects=False) as client:
        async def request(path, **kwargs):
            async with client.stream('POST', BASE + path, headers={'Authorization': f'Bearer {token}'},
                    extensions={'model_secrets': secrets}, **kwargs) as response:
                value = json.loads(await bounded(response, stage='prepare', secrets=secrets, limit=1024 * 1024))
                if not isinstance(value, dict):
                    raise protocol_failure('prepare')
                return value

        ticket = await request('/v1/uploads', json={'purpose': 'reference', 'mimeType': mime, 'bytes': len(data)})
        upload_id = str(UUID(ticket['id']))
        upload = ticket['upload']
        if upload['method'] != 'PUT' or not public_https_url(ticket['url']):
            raise protocol_failure('prepare')
        headers = httpx.Headers(upload['headers'])
        if (set(headers) != {'content-type', 'if-none-match'} or headers['content-type'] != mime
                or headers['if-none-match'] != '*'):
            raise protocol_failure('prepare')
        pinned, host_headers, extensions = await public_target(upload['url'], schemes=('https',),
            unsafe=lambda: protocol_failure('prepare'), unresolved=lambda: transport_failure('prepare'))
        headers.update(host_headers)
        extensions['model_secrets'] = secrets
        uploads[asset_id].update(id=upload_id, url=ticket['url'], status='uploading')
        await asyncio.to_thread(cache.save_submission, record)
        async with httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=transport, trust_env=False,
                timeout=httpx.Timeout(240, connect=15), follow_redirects=False) as storage:
            async with storage.stream('PUT', pinned, headers=headers, extensions=extensions, content=data) as response:
                await checked(response, stage='prepare', secrets=secrets)
        ready = await request('/v1/uploads/' + upload_id + '/complete')
        if (ready.get('id') != upload_id or ready.get('status') != 'ready'
                or ready.get('purpose') != 'reference' or ready.get('mimeType') != mime
                or ready.get('bytes') != len(data) or ready.get('url') != ticket['url']):
            raise protocol_failure('prepare')
        uploads[asset_id]['status'] = 'ready'
        await asyncio.to_thread(cache.save_submission, record)
        return ready['url']
