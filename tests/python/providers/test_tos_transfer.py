import hashlib
from datetime import datetime, timezone

import httpx
import pytest

from opendirector.integrations import tos_transfer as transfer

MOMENT = datetime(2026, 12, 4, 1, 2, 3, tzinfo=timezone.utc)
CREDS = ('AKLTtest', 'secret-key')
BUCKET = 'opendirector'
REGION = 'cn-beijing'


def test_presigned_url_is_reproducible_for_a_fixed_moment():
    first = transfer.presign(BUCKET, REGION, 'od/clip.mp4', *CREDS, now=MOMENT)
    second = transfer.presign(BUCKET, REGION, 'od/clip.mp4', *CREDS, now=MOMENT)
    assert first == second
    assert first.startswith('https://opendirector.tos-cn-beijing.volces.com/od/clip.mp4?')
    assert 'X-Tos-Algorithm=TOS4-HMAC-SHA256' in first
    assert 'X-Tos-Date=20261204T010203Z' in first
    assert 'X-Tos-Expires=3600' in first
    assert 'X-Tos-SignedHeaders=host' in first
    assert 'X-Tos-Credential=AKLTtest%2F20261204%2Fcn-beijing%2Ftos%2Frequest' in first


def test_presigned_url_covers_the_object_key_the_expiry_and_the_secret():
    base = transfer.presign(BUCKET, REGION, 'od/a.mp4', *CREDS, now=MOMENT)
    other_key = transfer.presign(BUCKET, REGION, 'od/b.mp4', *CREDS, now=MOMENT)
    other_expiry = transfer.presign(BUCKET, REGION, 'od/a.mp4', *CREDS, expires=60, now=MOMENT)
    other_secret = transfer.presign(BUCKET, REGION, 'od/a.mp4', 'AKLTtest', 'other', now=MOMENT)
    signatures = {url.rsplit('X-Tos-Signature=', 1)[1] for url in
                  (base, other_key, other_expiry, other_secret)}
    assert len(signatures) == 4


def test_object_url_encodes_each_path_segment():
    assert transfer.object_url(BUCKET, REGION, 'od/clip 1.mp4') == (
        'https://opendirector.tos-cn-beijing.volces.com/od/clip%201.mp4')


def test_put_signs_the_payload_and_reports_the_stored_bytes(tmp_path):
    media = tmp_path / 'clip.mp4'
    media.write_bytes(b'video-bytes')
    seen = {}

    def handler(request):
        seen['method'] = request.method
        seen['headers'] = dict(request.headers)
        seen['body'] = request.content
        return httpx.Response(200, text='')

    stored = transfer.put(None, BUCKET, REGION, 'od/clip.mp4', str(media), *CREDS,
                          content_type='video/mp4',
                          transport=httpx.MockTransport(handler), now=MOMENT)
    assert stored == 11
    assert seen['method'] == 'PUT'
    assert seen['body'] == b'video-bytes'
    assert seen['headers']['x-tos-content-sha256'] == hashlib.sha256(b'video-bytes').hexdigest()
    assert seen['headers']['x-tos-date'] == '20261204T010203Z'
    assert seen['headers']['content-type'] == 'video/mp4'
    assert seen['headers']['authorization'].startswith('TOS4-HMAC-SHA256 Credential=AKLTtest/')
    assert 'SignedHeaders=host;x-tos-content-sha256;x-tos-date' in seen['headers']['authorization']


def test_put_rejects_a_refused_upload(tmp_path):
    media = tmp_path / 'clip.mp4'
    media.write_bytes(b'x')
    transport = httpx.MockTransport(lambda request: httpx.Response(403, text='AccessDenied'))
    with pytest.raises(transfer.TransferError) as error:
        transfer.put(None, BUCKET, REGION, 'od/clip.mp4', str(media), *CREDS,
                     transport=transport, now=MOMENT)
    assert error.value.code == 'storage_rejected'
    assert 'AccessDenied' in str(error.value)


def test_put_reports_a_timeout_with_its_own_code(tmp_path):
    media = tmp_path / 'clip.mp4'
    media.write_bytes(b'x')

    def handler(request):
        raise httpx.ReadTimeout('slow', request=request)

    with pytest.raises(transfer.TransferError) as error:
        transfer.put(None, BUCKET, REGION, 'od/clip.mp4', str(media), *CREDS,
                     transport=httpx.MockTransport(handler), now=MOMENT)
    assert error.value.code == 'storage_timeout'


def test_put_reports_an_unreachable_endpoint_with_its_own_code(tmp_path):
    media = tmp_path / 'clip.mp4'
    media.write_bytes(b'x')

    def handler(request):
        raise httpx.ConnectError('dns', request=request)

    with pytest.raises(transfer.TransferError) as error:
        transfer.put(None, BUCKET, REGION, 'od/clip.mp4', str(media), *CREDS,
                     transport=httpx.MockTransport(handler), now=MOMENT)
    assert error.value.code == 'storage_unreachable'
