import pytest

from app.core.codes import IMPORTED_CAMERA_DELETE_VIA_CONNECTION, IMPORTED_CAMERA_READ_ONLY
from app.models.connection import Connection, ConnectionResource
from app.models.invitation import Invitation
from app.services.connection_sync.ufanet_cameras import materialize_ufanet_cameras
from tests.conftest import bearer, mint_test_token


@pytest.mark.asyncio
async def test_imported_camera_is_enabled_and_read_only(client, mk_user, mk_cam, sessionmaker_):
    owner = await mk_user('ucams-owner@example.org')
    guest = await mk_user('ucams-guest@example.org')
    rtsp_id = await mk_cam(owner)
    async with sessionmaker_() as db:
        connection = Connection(uid=owner, provider='ufanet-smart-home', name='Home', meta={}, enabled=1, added_at=1, updated_at=1)
        db.add(connection)
        await db.flush()
        db.add(ConnectionResource(connection_id=connection.id, resource_type='camera', external_id='001', name='Camera', capabilities={}, attributes={}, available=1, first_seen_at=1, last_seen_at=1))
        await db.flush()
        camera = (await materialize_ufanet_cameras(db, connection.id))[0]
        camera_id = camera.id
        connection_id = connection.id
        assert camera.enabled == 1 and camera.proto == 'ufanet-smart-home'
        camera.proto = None  # Existing row is repaired on resync without replacing it.
        await db.flush()
        assert (await materialize_ufanet_cameras(db, connection_id))[0] is camera
        assert camera.proto == 'ufanet-smart-home'
        db.add(Invitation(device_type='cams', device_id=camera_id, email='ucams-guest@example.org',
                          status='accepted', invited_by=owner, added_at=1))
        await db.commit()

    headers = bearer(await mint_test_token(owner))
    for user in (owner, guest):
        access = bearer(await mint_test_token(user))
        response = await client.get(f'/v1/cams/{camera_id}', headers=access)
        assert response.status_code == 200, response.text
        cam = response.json()['data']['cam']
        assert cam['protocol'] == 'ufanet-smart-home'
        assert ('password' in cam) == (user == owner)
        response = await client.get(f'/v1/cams/bulk/{camera_id}', headers=access)
        assert response.json()['data']['cams'][0]['protocol'] == 'ufanet-smart-home'
    response = await client.get(f'/v1/cams/{rtsp_id}', headers=headers)
    assert response.json()['data']['cam']['protocol'] == 'rtsp'
    response = await client.get('/v1/cams', headers=headers, params={
        'search': 'ufanet-smart-home', 'search_column': 'protocol', 'search_method': 'exactly',
    })
    assert [cam['id'] for cam in response.json()['data']['cams']] == [camera_id]
    response = await client.patch(f'/v1/cams/{camera_id}', headers=headers, json={'data': {'cam': {'enabled': 0}}})
    assert response.status_code == 400 and response.json()['code'] == IMPORTED_CAMERA_READ_ONLY == '399', response.text
    response = await client.delete(f'/v1/cams/{camera_id}', headers=headers)
    assert response.status_code == 400 and response.json()['code'] == IMPORTED_CAMERA_DELETE_VIA_CONNECTION == '400', response.text

    for partial in (False, True):
        response = await client.patch(f'/v1/cams/bulk/{camera_id}', headers=headers, json={
            'data': {'cams': [{'name': 'forbidden'}]}, 'options': {'partial_allowed': partial},
        })
        assert response.status_code == 400 and response.json()['code'] == IMPORTED_CAMERA_READ_ONLY
        response = await client.delete(f'/v1/cams/bulk/{camera_id}', headers=headers,
                                       params={'partial_allowed': str(partial).lower()})
        assert response.status_code == 400 and response.json()['code'] == IMPORTED_CAMERA_DELETE_VIA_CONNECTION

    response = await client.get('/v1/cams', headers=headers)
    assert response.status_code == 200, response.text
    assert any(cam['id'] == camera_id and cam['enabled'] == 1 for cam in response.json()['data']['cams'])
    async with sessionmaker_() as db:
        connection = await db.get(Connection, connection_id)
        connection.enabled = 0
        await db.commit()
    assert (await client.get(f'/v1/cams/{camera_id}', headers=headers)).status_code == 404
    async with sessionmaker_() as db:
        connection = await db.get(Connection, connection_id)
        connection.enabled = 1
        await db.commit()
    restored = await client.get(f'/v1/cams/{camera_id}', headers=headers)
    assert restored.status_code == 200
    assert restored.json()['data']['cam']['enabled'] == 1
