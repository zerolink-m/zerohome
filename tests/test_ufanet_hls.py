import asyncio
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from app.core.config import settings
from app.models.connection import Connection, ConnectionCredentials, ConnectionResource
from app.services.connection_sync.ufanet_cameras import materialize_ufanet_cameras
from tests.conftest import bearer, mint_test_token


@pytest.mark.asyncio
async def test_parallel_ucams_requests_share_login_and_renew_expired_session(monkeypatch):
    from ufanet_async import services
    from ufanet_async.exceptions import AuthenticationError

    from app.services import ufanet_ucams

    clients = []

    class FakeClient(services.UcamsClient):
        def __init__(self, config):
            self.config = config
            self.closed = False
            clients.append(self)

        async def start(self):
            pass

        async def login(self):
            await asyncio.sleep(0)

        async def close(self):
            self.closed = True

    async def get_details(client):
        await asyncio.sleep(0)
        return client

    async def get_after_expiry(client):
        if client is clients[0]:
            raise AuthenticationError("expired")
        return client

    async def request(operation, password="initial"):
        return await ufanet_ucams.request(81, "test", password, operation, description="test details")

    monkeypatch.setattr(services, "UcamsClient", FakeClient)
    try:
        assert await asyncio.gather(*(request(get_details) for _ in range(10))) == [clients[0]] * 10
        assert len(clients) == 1
        assert await asyncio.gather(*(request(get_after_expiry) for _ in range(10))) == [clients[1]] * 10
        assert len(clients) == 2 and clients[0].closed
        assert await request(get_details, password="rotated") is clients[2]
        assert clients[1].closed
    finally:
        await ufanet_ucams.close_all()
    assert all(client.closed for client in clients)


@pytest.mark.asyncio
@pytest.mark.parametrize("status, attempts", [(503, 2), (403, 1)])
async def test_ucams_retries_transient_camera_details_failure(monkeypatch, status, attempts):
    from ufanet_async import services
    from ufanet_async.exceptions import HTTPError

    from app.core.errors import AppError
    from app.services import ufanet_media, ufanet_ucams

    camera = SimpleNamespace(number="001")
    calls = []

    async def check_camera(db, cam):
        resource = SimpleNamespace(external_id=camera.number, connection_id=1)
        creds = SimpleNamespace(credentials={"contract": "test", "password": "test"})
        return resource, None, creds

    class FakeClient:
        def __init__(self, config):
            self.config = config

        async def start(self):
            return self

        async def close(self):
            pass

        async def login(self):
            pass

        async def get_camera_details(self, numbers):
            calls.append(numbers)
            if len(calls) == 1:
                raise HTTPError(status, "POST", "/cameras")
            return [camera]

    monkeypatch.setattr(ufanet_media, "check_camera", check_camera)
    monkeypatch.setattr(services, "UcamsClient", FakeClient)
    cam = SimpleNamespace(id=13)
    if status == 503:
        assert await ufanet_media.camera_details(None, cam) is camera
    else:
        with pytest.raises(AppError, match="Ucams unavailable"):
            await ufanet_media.camera_details(None, cam)
    assert calls == [[camera.number]] * attempts
    await ufanet_ucams.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize('archive', [False, True])
async def test_cloud_hls_playlist_and_resource(client, mk_user, sessionmaker_, monkeypatch, archive):
    from ufanet_async import services
    from app.services import ufanet_media, ufanet_ucams

    owner = await mk_user('hls-owner@example.org')
    other = await mk_user('hls-other@example.org')
    async with sessionmaker_() as db:
        connection = Connection(uid=owner, provider='ufanet-smart-home', name='Home', meta={}, enabled=1, added_at=1, updated_at=1)
        db.add(connection)
        await db.flush()
        db.add(ConnectionCredentials(connection_id=connection.id, credentials={'contract': '001', 'password': 'secret'}, updated_at=1))
        db.add(ConnectionResource(connection_id=connection.id, resource_type='camera', external_id='001', name='Camera', capabilities={}, attributes={}, available=1, first_seen_at=1, last_seen_at=1))
        await db.flush()
        cam = (await materialize_ufanet_cameras(db, connection.id))[0]
        cam.enabled = 1
        cam_id = cam.id
        connection_id = connection.id
        await db.commit()

    class FakeClient(services.UcamsClient):
        def __init__(self, config):
            self.config = config
        async def start(self):
            return self
        async def close(self):
            pass
        async def login(self):
            return True
        async def get_camera_details(self, numbers):
            assert numbers == ['001']
            return [SimpleNamespace(number='001', server={'domain': 'cam.ufanet.ru'}, token_l='live-secret', token_r='archive-secret')]

    calls = []
    async def fake_fetch(url, host, limit):
        ufanet_media.checked_url(url, host)
        calls.append(url)
        if urlsplit(url).path.endswith('.m3u8'):
            assert ('archive-secret' if archive else 'live-secret') in url
            return b'#EXTM3U\n#EXTINF:2,\nseg.ts?token=upstream-secret\n', 'application/vnd.apple.mpegurl'
        assert url.endswith('seg.ts?token=upstream-secret')
        return b'segment', 'video/mp2t'

    monkeypatch.setattr(services, 'UcamsClient', FakeClient)
    monkeypatch.setattr(ufanet_media, 'fetch', fake_fetch)
    monkeypatch.setattr(settings, 'HLS_ENABLED', True)
    token = await mint_test_token(owner)
    path = f'/v1/cams/{cam_id}/hls/' + ('archive/playlist.m3u8?start=100&duration=60&' if archive else 'playlist.m3u8?') + f'token={token}'
    response = await client.get(path)
    assert response.status_code == 200, response.text
    assert 'secret' not in response.text
    cam_url = f'/v1/cams/{cam_id}'
    info = (await client.get(cam_url, headers=bearer(token))).json()['data']['cam']
    assert info['last_watched'] is None
    segment = next(line for line in response.text.splitlines() if not line.startswith('#'))
    resource = await client.get(str(response.url.join(segment)))
    assert resource.status_code == 200, resource.text
    assert resource.content == b'segment'
    info = (await client.get(cam_url, headers=bearer(token))).json()['data']['cam']
    if archive:
        assert info['last_watched'] is None and info['last_watched_by'] is None
    else:
        assert info['last_watched'] is not None and info['last_watched_by'] == owner
    assert 'no-store' in resource.headers['cache-control'] or 'no-cache' in resource.headers['cache-control']
    denied = await client.get(path.replace(token, await mint_test_token(other)))
    assert denied.status_code in (403, 404)
    assert len(calls) == 2
    await ufanet_ucams.close_all()
    async with sessionmaker_() as db:
        connection = await db.get(Connection, connection_id)
        connection.enabled = 0
        await db.commit()
    revoked = await client.get(str(response.url.join(segment)))
    assert revoked.status_code == 404
    assert len(calls) == 2
    await ufanet_ucams.close_all()


def test_segment_descriptor_survives_playlist_window_and_is_bound(monkeypatch):
    from app.services import ufanet_media, ufanet_ucams

    monkeypatch.setattr(settings, 'JWT_SECRET_SHARE', 'shared-test-secret')
    old = 'https://cam.ufanet.ru/old.ts?token=private'
    token = ufanet_media.seal_resource(12, old, 'cam.ufanet.ru', 'live')
    assert 'private' not in token
    assert ufanet_media.open_resource(token, 12, 'live') == (old, 'cam.ufanet.ru')
    with pytest.raises(ValueError):
        ufanet_media.open_resource(token, 13, 'live')
    with pytest.raises(ValueError):
        ufanet_media.open_resource(token, 12, 'archive:1:60')


def test_hls_rejects_external_resources():
    from app.services.ufanet_media import entries
    with pytest.raises(ValueError):
        entries('#EXTM3U\nhttps://evil.example/segment.ts\n', 'https://cam.ufanet.ru/001/index.m3u8', 'cam.ufanet.ru')
    with pytest.raises(ValueError):
        entries('#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="https://evil.example/key"\n', 'https://cam.ufanet.ru/001/index.m3u8', 'cam.ufanet.ru')
