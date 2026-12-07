"""Object storage transfer for media the provider must fetch by URL."""
from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

import httpx

from .http_settings import trust_environment

ALGORITHM = 'TOS4-HMAC-SHA256'
SERVICE = 'tos'
UNSIGNED = 'UNSIGNED-PAYLOAD'


class TransferError(RuntimeError):
    def __init__(self, code, detail=''):
        super().__init__(detail or code)
        self.code = code


def _sign(key, message):
    return hmac.new(key, message.encode(), hashlib.sha256).digest()


def _signing_key(secret, date, region):
    key = _sign(secret.encode(), date)
    key = _sign(key, region)
    key = _sign(key, SERVICE)
    return _sign(key, 'request')


def _canonical_uri(key):
    return '/' + quote(key.lstrip('/'), safe='/~')


def _scope(date, region):
    return f'{date}/{region}/{SERVICE}/request'


def endpoint(region):
    return f'tos-{region}.volces.com'


def object_url(bucket, region, key):
    return f'https://{bucket}.{endpoint(region)}/{quote(key.lstrip("/"), safe="/~")}'


def presign(bucket, region, key, access_key, secret_key, *, expires=3600, now=None,
            method='GET'):
    moment = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    stamp = moment.strftime('%Y%m%dT%H%M%SZ')
    date = stamp[:8]
    host = f'{bucket}.{endpoint(region)}'
    query = {
        'X-Tos-Algorithm': ALGORITHM,
        'X-Tos-Credential': f'{access_key}/{_scope(date, region)}',
        'X-Tos-Date': stamp,
        'X-Tos-Expires': str(int(expires)),
        'X-Tos-SignedHeaders': 'host',
    }
    canonical_query = '&'.join(f'{quote(k, safe="-_.~")}={quote(v, safe="-_.~")}'
                               for k, v in sorted(query.items()))
    canonical_request = '\n'.join([method, _canonical_uri(key), canonical_query,
                                   f'host:{host}\n', 'host', UNSIGNED])
    scope = _scope(date, region)
    string_to_sign = '\n'.join([ALGORITHM, stamp, scope,
                                hashlib.sha256(canonical_request.encode()).hexdigest()])
    signature = hmac.new(_signing_key(secret_key, date, region), string_to_sign.encode(),
                         hashlib.sha256).hexdigest()
    return f'https://{host}{_canonical_uri(key)}?{canonical_query}&X-Tos-Signature={signature}'


def authorization(bucket, region, key, access_key, secret_key, payload_hash, *,
                  now=None, method='PUT'):
    moment = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    stamp = moment.strftime('%Y%m%dT%H%M%SZ')
    date = stamp[:8]
    host = f'{bucket}.{endpoint(region)}'
    signed = 'host;x-tos-content-sha256;x-tos-date'
    canonical_headers = (f'host:{host}\n'
                         f'x-tos-content-sha256:{payload_hash}\n'
                         f'x-tos-date:{stamp}\n')
    canonical_request = '\n'.join([method, _canonical_uri(key), '', canonical_headers,
                                   signed, payload_hash])
    scope = _scope(date, region)
    string_to_sign = '\n'.join([ALGORITHM, stamp, scope,
                                hashlib.sha256(canonical_request.encode()).hexdigest()])
    signature = hmac.new(_signing_key(secret_key, date, region), string_to_sign.encode(),
                         hashlib.sha256).hexdigest()
    headers = {
        'x-tos-content-sha256': payload_hash,
        'x-tos-date': stamp,
        'Authorization': (f'{ALGORITHM} Credential={access_key}/{scope}, '
                          f'SignedHeaders={signed}, Signature={signature}'),
    }
    return headers


def put(session_settings, bucket, region, key, path, access_key, secret_key, *,
        content_type='application/octet-stream', transport=None, now=None):
    with open(path, 'rb') as handle:
        payload = handle.read()
    payload_hash = hashlib.sha256(payload).hexdigest()
    headers = authorization(bucket, region, key, access_key, secret_key, payload_hash,
                            now=now)
    headers['Content-Type'] = content_type
    url = object_url(bucket, region, key)
    try:
        with httpx.Client(transport=transport,
                          trust_env=trust_environment(url, config=session_settings),
                          timeout=httpx.Timeout(300, connect=15)) as client:
            response = client.put(url, content=payload, headers=headers)
    except httpx.TimeoutException as exc:
        raise TransferError('storage_timeout', str(exc)) from exc
    except httpx.HTTPError as exc:
        raise TransferError('storage_unreachable', str(exc)) from exc
    if response.status_code >= 400:
        raise TransferError('storage_rejected', response.text[:400])
    return len(payload)
