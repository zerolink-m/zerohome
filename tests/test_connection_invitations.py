import asyncio
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.security import TokenPayload
from app.models.cams import Cam
from app.models.connection import Connection, ConnectionCredentials, ConnectionResource
from app.models.invitation import Invitation
from app.models.motion_event import MotionEvent
from app.models.switch import Switch
from app.models.user import User
from app.routers.cams import _common, webrtc
from app.routers.cams.stream_ptz import _guest_chunks
from app.services import connection_sync, ufanet_media
from app.services.connection_sync.ufanet_cameras import materialize_ufanet_cameras
from app.services.connection_sync.ufanet_skuds import materialize_ufanet_skuds
from tests.conftest import bearer, mint_test_token
from tests.test_webrtc_ws import ws_connect


async def _auth(user_id, role="user"):
    return bearer(await mint_test_token(user_id, role))


async def _invite(client, headers, kind, object_id, email):
    return await client.post("/v1/invitations", headers=headers, json={"data": {"invitation": {
        "device_type": kind, "device_id": object_id, "email": email,
    }}})


def _invitation_id(response):
    assert response.status_code == 201, response.text
    return response.json()["data"]["invitation"]["id"]


async def _add_resource(db, connection_id, resource_type, external_id):
    resource = ConnectionResource(
        connection_id=connection_id, resource_type=resource_type, external_id=external_id,
        name=external_id, capabilities={"open": True} if resource_type == "skud" else {},
        attributes={}, available=1, first_seen_at=1, last_seen_at=1,
    )
    db.add(resource)
    await db.flush()
    return resource.id


@pytest.fixture
async def accounts(mk_user):
    owner = await mk_user("owner@example.org")
    guest = await mk_user("guest@example.org")
    admin = await mk_user("admin@example.org", role="admin")
    return await _auth(owner), await _auth(guest), await _auth(admin, "admin"), owner, guest


@pytest.fixture
async def home(accounts, sessionmaker_):
    async with sessionmaker_() as db:
        connection = Connection(
            uid=accounts[3], provider="ufanet-smart-home", name="Home",
            meta={"contract": "hidden-contract"}, last_sync_error="hidden-upstream-error",
            enabled=1, added_at=1, updated_at=1,
        )
        db.add(connection)
        await db.flush()
        await _add_resource(db, connection.id, "camera", "Camera")
        await _add_resource(db, connection.id, "skud", "Door")
        camera = (await materialize_ufanet_cameras(db, connection.id))[0]
        door = (await materialize_ufanet_skuds(db, connection.id))[0]
        await db.commit()
        return connection.id, camera.id, door.id


async def test_connection_acceptance_replaces_only_covered_invites_and_allows_device_use(
    client, accounts, home, sessionmaker_, mk_cam, monkeypatch,
):
    owner, guest, _, uid, _ = accounts
    connection_id, camera_id, door_id = home
    standalone = await mk_cam(uid)
    existing = _invitation_id(await _invite(client, owner, "cams", camera_id, "guest@example.org"))
    assert (await client.post(f"/v1/invitations/{existing}/accept", headers=guest)).status_code == 200
    pending = _invitation_id(await _invite(client, owner, "switches", door_id, "guest@example.org"))
    unrelated = _invitation_id(await _invite(client, owner, "cams", standalone, "guest@example.org"))
    another_recipient = _invitation_id(await _invite(client, owner, "cams", camera_id, "another@example.org"))
    invite_id = _invitation_id(await _invite(client, owner, "connections", connection_id, "Guest@example.org"))
    assert (await client.get(f"/v1/connections/{connection_id}", headers=guest)).status_code == 404
    assert (await client.get(f"/v1/cams/{camera_id}", headers=guest)).status_code == 200
    assert (await client.get(f"/v1/invitations/{pending}", headers=guest)).status_code == 200
    assert (await client.post(f"/v1/invitations/{invite_id}/accept", headers=guest)).status_code == 200
    assert (await client.post(f"/v1/invitations/{invite_id}/accept", headers=guest)).json()["code"] == "007"
    assert (await client.get(f"/v1/invitations/{existing}", headers=guest)).status_code == 404
    assert (await client.post(f"/v1/invitations/{pending}/accept", headers=guest)).status_code == 404
    assert (await client.get(f"/v1/invitations/{unrelated}", headers=guest)).status_code == 200
    assert (await client.get(f"/v1/invitations/{another_recipient}", headers=owner)).status_code == 200
    assert (await _invite(client, owner, "cams", camera_id, "guest@example.org")).json()["code"] == "396"

    for path in (f"/v1/connections/{connection_id}", "/v1/connections", f"/v1/connections/bulk/{connection_id}"):
        response = await client.get(path, headers=guest)
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        connection = data["connection"] if "connection" in data else data["connections"][0]
        assert connection["meta"] == {} and connection["last_sync_error"] is None
    assert (await client.get(f"/v1/cams/{camera_id}", headers=guest)).status_code == 200
    assert (await client.get(f"/v1/switches/{door_id}", headers=guest)).status_code == 200
    async with sessionmaker_() as db:
        db.add(ConnectionCredentials(connection_id=connection_id, credentials={
            "contract": "001", "password": "hidden",
        }, updated_at=1))
        # Imported Ufanet cameras do not normally advertise PTZ; enable it on
        # this fixture to exercise authorization independently of hardware.
        (await db.get(Cam, camera_id)).control_proto = "onvif"
        event = MotionEvent(cam_id=camera_id, detected_at=1, object_type="person", confidence=0.9,
                            object_size=10, photo_filename="person.jpg")
        db.add(event)
        await db.flush()
        event_id = event.id
        await db.commit()
    open_door = AsyncMock(return_value=True)
    get_ptz = AsyncMock(return_value={"pan": 0, "tilt": 0, "zoom": 0})
    move_ptz = AsyncMock()
    monkeypatch.setattr("app.services.ufanet_open.open_shared", open_door)
    monkeypatch.setattr("app.services.onvif_client.get_status", get_ptz)
    monkeypatch.setattr("app.services.onvif_client.absolute_move", move_ptz)
    open_url = f"/v1/switches/{door_id}/open"
    ptz_url = f"/v1/cams/{camera_id}/ptz"
    motion_url = f"/v1/cams/{camera_id}/motion"
    assert (await client.post(open_url, headers=guest)).status_code == 200
    open_door.assert_awaited_once_with("001", "hidden", "Door")
    assert (await client.get(ptz_url, headers=guest)).status_code == 200
    assert (await client.post(ptz_url, headers=guest, json={"data": {"ptz": {"pan": 0.5}}})).status_code == 200
    get_ptz.assert_awaited_once()
    move_ptz.assert_awaited_once()
    motion_events = await client.get(f"/v1/cams/{camera_id}/motion_events", headers=guest)
    assert motion_events.json()["data"]["motion_events"][0]["id"] == event_id
    assert (await client.get(f"/v1/motion_events/{event_id}", headers=guest)).status_code == 200
    assert (await client.delete(f"/v1/motion_events/{event_id}", headers=guest)).status_code == 403
    assert (await client.post(f"{motion_url}/stop", headers=guest)).status_code == 403
    for resource, device_id in (("cam", camera_id), ("switch", door_id)):
        path = f"/v1/{resource}s/{device_id}"
        update = {"data": {resource: {"name": "unauthorized rename"}}}
        assert (await client.patch(path, headers=guest, json=update)).status_code in (403, 404)
        assert (await client.delete(path, headers=guest)).status_code in (403, 404)
    assert (await client.delete(f"/v1/connections/{connection_id}", headers=guest)).status_code == 403
    assert (await client.post(f"/v1/connections/{connection_id}/sync", headers=guest)).status_code == 403
    assert (await _invite(client, guest, "cams", camera_id, "third@example.org")).status_code == 403

    async def screenshot(db, cam):
        assert cam.id == camera_id
        return b"snapshot"

    async def playlist(db, cam, *time_range):
        assert cam.id == camera_id
        return "#EXTM3U\n#EXTINF:2,\nsegment.ts\n", "https://cam.ufanet.ru/live/index.m3u8", "cam.ufanet.ru"

    monkeypatch.setattr(ufanet_media, "screenshot", screenshot)
    monkeypatch.setattr(ufanet_media, "playlist", playlist)
    monkeypatch.setattr(ufanet_media, "check_camera", AsyncMock())
    monkeypatch.setattr(ufanet_media, "fetch", AsyncMock(return_value=(b"archive", "video/mp2t")))
    monkeypatch.setattr(settings, "HLS_ENABLED", True)
    assert (await client.get(f"/v1/cams/{camera_id}/snapshot", headers=guest)).content == b"snapshot"
    assert (await client.get(f"/v1/cams/{camera_id}/hls/playlist.m3u8", headers=guest)).status_code == 200
    archive_base = f"/v1/cams/{camera_id}/hls/archive/"
    archive = await client.get(f"{archive_base}playlist.m3u8?start=1&duration=10", headers=guest)
    assert archive.status_code == 200, archive.text
    archive_segment = archive_base + next(line for line in archive.text.splitlines() if line.startswith("resource/"))
    segment = await client.get(archive_segment, headers=guest)
    assert segment.content == b"archive"
    assert "no-store" in segment.headers["Cache-Control"]

    async with sessionmaker_() as db:
        await _add_resource(db, connection_id, "camera", "New Camera")
        cameras = await materialize_ufanet_cameras(db, connection_id)
        new_cam = next(cam.id for cam in cameras if cam.name == "New Camera")
        await db.commit()
    assert (await client.get(f"/v1/cams/bulk/{camera_id},{new_cam}", headers=guest)).status_code == 200
    assert (await client.delete(f"/v1/invitations/{invite_id}", headers=guest)).status_code == 200
    for path in (f"/v1/connections/{connection_id}", f"/v1/cams/{camera_id}", f"/v1/cams/{new_cam}",
                 archive_segment, ptz_url):
        assert (await client.get(path, headers=guest)).status_code == 404
    assert (await client.post(open_url, headers=guest)).status_code == 404
    assert (await client.get(f"/v1/cams/{camera_id}/motion_events", headers=guest)).status_code == 403
    open_door.assert_awaited_once()


async def test_connection_invitation_survives_email_change_but_revokes_on_rebinding(
    client, accounts, home, sessionmaker_, mk_user, monkeypatch,
):
    owner, guest, admin, _, guest_id = accounts
    connection_id, _, _ = home
    invite_id = _invitation_id(await _invite(client, admin, "connections", connection_id, "guest@example.org"))
    async with sessionmaker_() as db:
        invitation = await db.get(Invitation, invite_id)
        assert invitation.recipient_id == guest_id
        assert invitation.status == "pending"
        (await db.get(User, guest_id)).email = "renamed@example.org"
        await db.commit()
    new_email_holder = await _auth(await mk_user("guest@example.org"))
    assert (await client.post(f"/v1/invitations/{invite_id}/accept", headers=new_email_holder)).status_code == 404
    assert (await _invite(client, owner, "connections", connection_id, "renamed@example.org")).json()["code"] == "396"
    assert (await client.post(f"/v1/invitations/{invite_id}/accept", headers=admin)).status_code == 200
    connection_url = f"/v1/connections/{connection_id}"
    assert (await client.get(connection_url, headers=guest)).status_code == 200
    assert (await client.get(connection_url, headers=new_email_holder)).status_code == 404
    assert (await client.get(f"/v1/invitations/{invite_id}", headers=new_email_holder)).status_code == 404
    assert (await client.get(f"/v1/invitations/{invite_id}", headers=owner)).status_code == 200
    assert (await _invite(client, owner, "connections", connection_id, "renamed@example.org")).json()["code"] == "396"

    async def sync(_):
        pass

    monkeypatch.setattr(connection_sync, "sync_connection_now", sync)

    async def patch(**fields):
        response = await client.patch(connection_url, headers=owner, json={"data": {"connection": fields}})
        assert response.status_code == 200, response.text

    await patch(name="Renamed", meta={"contract": "hidden-contract", "password": "rotated"})
    assert (await client.get(connection_url, headers=guest)).status_code == 200
    await patch(enabled=0)
    assert (await client.get(connection_url, headers=guest)).status_code == 404
    await patch(enabled=1)
    assert (await client.get(connection_url, headers=guest)).status_code == 200
    await patch(meta={"contract": "different", "password": "new"})
    assert (await client.get(connection_url, headers=guest)).status_code == 404
    assert (await client.get(f"/v1/invitations/{invite_id}", headers=guest)).status_code == 404
    pending = _invitation_id(await _invite(client, owner, "connections", connection_id, "renamed@example.org"))
    assert (await client.delete(connection_url, headers=owner)).status_code == 200
    assert (await client.get(f"/v1/invitations/{pending}", headers=guest)).status_code == 404


async def test_inherited_switch_state_and_live_stream_revocation(client, accounts, home, sessionmaker_, monkeypatch):
    owner, guest, _, owner_id, guest_id = accounts
    connection_id, camera_id, _ = home
    async with sessionmaker_() as db:
        switch_connection = Connection(
            uid=owner_id, provider="tuya_cloud", name="Switch connection", meta={}, enabled=1, added_at=1, updated_at=1,
        )
        db.add(switch_connection)
        await db.flush()
        switch = Switch(
            ownuser=owner_id, connection_id=switch_connection.id, added_by="auto", is_master=1,
            external_id="switch", enabled=1, name="Switch", control_proto="tuya_cloud",
            state=1, state_updated_at=1, added_at=1, updated_at=1,
        )
        db.add(switch)
        await db.commit()
        switch_connection_id, switch_id = switch_connection.id, switch.id
    res = await client.post("/v1/invitations/bulk", headers=owner, json={"data": {"invitations": [
        {"device_type": "connections", "device_id": cid, "email": "guest@example.org"}
        for cid in (connection_id, switch_connection_id)
    ]}})
    assert res.status_code == 201, res.text
    ids = {item["device_id"]: item["id"] for item in res.json()["data"]["invitations"]}
    for iid in ids.values():
        assert (await client.post(f"/v1/invitations/{iid}/accept", headers=guest)).status_code == 200

    switch_url = f"/v1/switches/{switch_id}"
    state_url = f"{switch_url}/state"
    assert (await client.get(switch_url, headers=guest)).json()["data"]["switch"]["state"] == 1
    set_state = AsyncMock()
    monkeypatch.setattr("app.services.switch_client.set_state", set_state)
    state_update = {"data": {"state": {"state": 0}}}
    response = await client.post(state_url, headers=guest, json=state_update)
    assert response.status_code == 200, response.text
    assert (await client.get(switch_url, headers=guest)).json()["data"]["switch"]["state"] == 0
    set_state.assert_awaited_once()

    monkeypatch.setattr(_common, "_VIEWER_RECHECK_SECONDS", 0.1)
    viewer = TokenPayload(kind="access", uid=guest_id, sid=0, role="user", iat=0, exp=0)
    queue = asyncio.Queue()
    queue.put_nowait(b"live")
    chunks = _guest_chunks(queue, camera_id, viewer)
    assert await anext(chunks) == b"live"
    assert (await client.delete(f"/v1/invitations/{ids[connection_id]}", headers=owner)).status_code == 200
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(anext(chunks), timeout=5)
    assert (await client.get(switch_url, headers=guest)).status_code == 200
    async with sessionmaker_() as db:
        assert (await db.scalars(select(Invitation.device_id).where(
            Invitation.device_type == "connections",
        ))).all() == [switch_connection_id]
    assert (await client.delete(f"/v1/invitations/{ids[switch_connection_id]}", headers=owner)).status_code == 200
    assert (await client.post(state_url, headers=guest, json=state_update)).status_code == 404
    set_state.assert_awaited_once()


async def test_webrtc_releases_guest_session_when_revoked_during_signaling(client, app, accounts, home, monkeypatch):
    owner, guest, _, _, _ = accounts
    connection_id, camera_id, _ = home
    invite_id = _invitation_id(await _invite(client, owner, "connections", connection_id, "guest@example.org"))
    assert (await client.post(f"/v1/invitations/{invite_id}/accept", headers=guest)).status_code == 200
    monkeypatch.setattr(settings, "WEBRTC_ENABLED", True)
    monkeypatch.setattr(_common, "_VIEWER_RECHECK_SECONDS", 0.1)
    relay = AsyncMock()
    monkeypatch.setattr(webrtc.ufanet_live.Relay, "open", AsyncMock(return_value=relay))
    monkeypatch.setattr(webrtc.webrtc_manager, "create_session", AsyncMock())
    monkeypatch.setattr(webrtc.webrtc_manager, "create_offer", AsyncMock(return_value="v=0 fake"))
    close_session = AsyncMock()
    monkeypatch.setattr(webrtc.webrtc_manager, "close_session", close_session)
    signaling = asyncio.Event()

    async def stalled_offer():
        signaling.set()
        await asyncio.Future()

    token = guest["Authorization"].removeprefix("Bearer ")
    socket = asyncio.create_task(ws_connect(app, camera_id, token, on_offer=stalled_offer))
    try:
        await asyncio.wait_for(signaling.wait(), timeout=5)
        assert (await client.delete(f"/v1/invitations/{invite_id}", headers=owner)).status_code == 200
        assert (await socket)[:2] == (True, 1008)
        close_session.assert_awaited_once()
        relay.close.assert_awaited_once()
    finally:
        if not socket.done():
            socket.cancel()
            await asyncio.gather(socket, return_exceptions=True)
