from tests.conftest import mint_test_token
import time

import pytest
from sqlalchemy import BigInteger
from sqlalchemy.ext.compiler import compiles

from app.models.motion_event import MotionEvent
from tests.conftest import bearer


@compiles(BigInteger, "sqlite")
def _bigint_as_integer(type_, compiler, **kw):
    # SQLite only autoincrements INTEGER PRIMARY KEY (push_settings / motion_events use BigInteger ids)
    return "INTEGER"


async def tok(uid, role="user"):
    return await mint_test_token(uid, role)


@pytest.fixture
async def setup(mk_user, mk_cam):
    owner = await mk_user("owner@x.io")
    other = await mk_user("other@x.io")
    admin = await mk_user("adm@x.io", role="admin")
    cam = await mk_cam(owner)
    return owner, other, admin, cam


# ---------------- push settings ----------------
async def test_push_settings_get_and_patch(client, setup):
    owner, other, _, cam = setup
    url = f"/v1/cams/{cam}/push-settings"
    r = await client.get(url, headers=bearer(await tok(owner)))
    assert r.status_code == 200 and r.json()["code"] == "000"
    ps = r.json()["data"]["push_settings"]
    assert ps["device_id"] == cam and ps["enabled"] == 1

    body = {"data": {"push_settings": {"notify_offline": 0}}}
    r = await client.patch(url, headers=bearer(await tok(owner)), json=body)
    assert r.json()["code"] == "002"
    assert r.json()["data"]["push_settings"]["notify_offline"] == 0
    # same values again: not changed
    r = await client.patch(url, headers=bearer(await tok(owner)), json=body)
    assert r.json()["code"] == "007"


async def test_push_settings_validation_and_access(client, setup):
    owner, other, _, cam = setup
    url = f"/v1/cams/{cam}/push-settings"
    r = await client.patch(url, headers=bearer(await tok(owner)), json={"enabled": 0})
    assert r.json()["code"] == "269"
    r = await client.patch(url, headers=bearer(await tok(owner)),
                           json={"data": {"push_settings": {"enabled": 5}}})
    assert r.json()["code"] == "269" and "enabled" in r.json()["error"]["fields"]
    r = await client.patch(url, headers=bearer(await tok(owner)),
                           json={"data": {"push_settings": {"bogus": 1}}})
    assert r.json()["code"] == "269"
    assert (await client.get(url, headers=bearer(await tok(other)))).json()["code"] == "189"
    assert (await client.get("/v1/cams/9999/push-settings", headers=bearer(await tok(owner)))).json()["code"] == "215"


# ---------------- motion ----------------
@pytest.fixture
async def events(sessionmaker_, setup):
    _, _, _, cam = setup
    now = int(time.time())
    async with sessionmaker_() as s:
        for i, t in enumerate(["person", "car", "person"]):
            s.add(MotionEvent(cam_id=cam, detected_at=now + i, object_type=t, confidence=0.9,
                              object_size=0.1, photo_filename=f"{i}.jpg"))
        await s.commit()
    return cam


async def test_motion_events_list_get_delete(client, setup, events):
    owner, other, _, cam = setup
    h = bearer(await tok(owner))
    r = await client.get(f"/v1/cams/{cam}/motion/events", headers=h)
    d = r.json()["data"]
    assert r.json()["code"] == "000" and d["settings"]["total"] == 3
    times = [e["detected_at"] for e in d["motion_events"]]
    assert times == sorted(times, reverse=True)  # newest first by default

    r = await client.get(f"/v1/cams/{cam}/motion/events?search=person&search_column=object_type&search_method=equals", headers=h)
    assert r.json()["data"]["settings"]["total"] == 2

    eid = d["motion_events"][0]["id"]
    r = await client.get(f"/v1/motion/events/{eid}", headers=h)
    assert r.json()["data"]["motion_event"]["id"] == eid
    assert (await client.get(f"/v1/motion/events/{eid}", headers=bearer(await tok(other)))).json()["code"] == "189"

    assert (await client.delete(f"/v1/motion/events/{eid}", headers=bearer(await tok(other)))).json()["code"] == "189"
    r = await client.delete(f"/v1/motion/events/{eid}", headers=h)
    assert r.json()["code"] == "009" and r.json()["data"]["motion_event"] == {"id": eid}
    assert (await client.get(f"/v1/motion/events/{eid}", headers=h)).json()["code"] == "215"


async def test_motion_events_empty_and_bad_limit(client, setup):
    owner, _, _, cam = setup
    r = await client.get(f"/v1/cams/{cam}/motion/events", headers=bearer(await tok(owner)))
    assert r.json()["code"] == "019" and r.json()["data"]["motion_events"] == []
    r = await client.get(f"/v1/cams/{cam}/motion/events?limit=500", headers=bearer(await tok(owner)))
    assert r.json()["code"] == "158"


async def test_motion_control(client, setup, monkeypatch, sessionmaker_):
    from app.models.user import User
    from app.services import motion_detection
    owner, other, _, cam = setup
    state = {"on": False}

    async def start(cid):
        state["on"] = True
        return True

    async def stop(cid):
        state["on"] = False
        return True

    monkeypatch.setattr(motion_detection, "start_motion_detection", start)
    monkeypatch.setattr(motion_detection, "stop_motion_detection", stop)
    monkeypatch.setattr(motion_detection, "is_motion_detection_active", lambda cid: state["on"])
    h = bearer(await tok(owner))

    # owner not allowed motion detection yet
    assert (await client.post(f"/v1/cams/{cam}/motion/start", headers=h)).json()["code"] == "189"
    async with sessionmaker_() as s:
        (await s.get(User, owner)).motion_detection_allowed = 1
        await s.commit()
    r = await client.post(f"/v1/cams/{cam}/motion/start", headers=h)
    assert r.json()["code"] == "000" and r.json()["data"]["motion"] == {"cam_id": cam, "started": True, "is_active": True}
    r = await client.get(f"/v1/cams/{cam}/motion/status", headers=h)
    assert r.json()["data"]["motion"]["is_active"] is True
    r = await client.post(f"/v1/cams/{cam}/motion/stop", headers=h)
    assert r.json()["data"]["motion"]["is_active"] is False
    assert (await client.post(f"/v1/cams/{cam}/motion/stop", headers=bearer(await tok(other)))).json()["code"] == "189"


async def test_cluster_motion_control_changes_shared_desired_state(client, setup, monkeypatch, sessionmaker_):
    from unittest.mock import AsyncMock, Mock

    from app.core.config import settings
    from app.models.cams import Cam
    from app.models.node import Assignment
    from app.models.user import User
    from app.routers import motion

    owner, _, _, cam = setup
    monkeypatch.setattr(settings, "CLUSTER_ENABLED", True)
    start, stop, reconcile = AsyncMock(), AsyncMock(), Mock()
    monkeypatch.setattr(motion.motion_detection, "start_motion_detection", start)
    monkeypatch.setattr(motion.motion_detection, "stop_motion_detection", stop)
    monkeypatch.setattr(motion, "request_reconcile", reconcile)
    async with sessionmaker_() as db:
        (await db.get(User, owner)).motion_detection_allowed = 1
        db.add(Assignment(
            function="motion", resource_id=cam, owner_node_id="remote", motion_active=True,
            expires_at=int(time.time()) + 60,
        ))
        await db.commit()
    h = bearer(await tok(owner))
    prefs = {"data": {"push_settings": {"motion_detection_enabled": 1}}}
    assert (await client.patch(f"/v1/cams/{cam}/push-settings", headers=h, json=prefs)).status_code == 200
    path = f"/v1/cams/{cam}/motion"
    initial = await client.get(f"{path}/status", headers=h)
    assert initial.json()["data"]["motion"]["is_active"] is True
    assert (await client.post(f"{path}/stop", headers=h)).json()["data"]["motion"]["stopped"]
    async with sessionmaker_() as db:
        assert (await db.get(Cam, cam)).motion_paused
    assert (await client.post(f"{path}/start", headers=h)).json()["data"]["motion"]["started"]
    async with sessionmaker_() as db:
        assert not (await db.get(Cam, cam)).motion_paused
    assert reconcile.call_count == 2
    start.assert_not_awaited()
    stop.assert_not_awaited()


async def test_owner_permission_and_delete_run_camera_hooks_after_commit(
    client, setup, monkeypatch, sessionmaker_,
):
    from unittest.mock import AsyncMock

    from app.models.cams import Cam
    from app.services import camera_deletion, motion_detection

    owner, _, admin, cam = setup
    h = bearer(await tok(admin, "admin"))
    start = AsyncMock()
    monkeypatch.setattr(motion_detection, "start_motion_detection", start)
    body = {"data": {"user": {"motion_detection_allowed": 1}}}
    assert (await client.patch(f"/v1/users/{owner}", headers=h, json=body)).status_code == 200
    start.assert_awaited_once_with(cam)

    async def verify_committed(cam_id):
        async with sessionmaker_() as db:
            assert await db.get(Cam, cam_id) is None

    cleanup = AsyncMock(side_effect=verify_committed)
    monkeypatch.setattr(camera_deletion, "cleanup_camera", cleanup)
    assert (await client.delete(f"/v1/users/{owner}", headers=h)).status_code == 200
    cleanup.assert_awaited_once_with(cam)


# ---------------- stats ----------------
async def test_real_request_errors_and_recent_old_sessions_appear_in_stats(client, setup, sessionmaker_):
    from sqlalchemy import update

    from app.models.session import Session
    from app.services import stats_collector

    owner, _, admin, _ = setup
    owner_headers = bearer(await tok(owner))
    admin_headers = bearer(await tok(admin, "admin"))
    async with sessionmaker_() as db:
        await db.execute(update(Session).where(Session.uid == owner).values(updated_at=1))
        await db.commit()
    before = stats_collector.get_error_stats()["http_4xx"]
    assert (await client.get("/v1/cams/987654", headers=owner_headers)).status_code == 404
    errors = await client.get("/v1/stats/errors", headers=admin_headers)
    assert errors.json()["data"]["errors"]["http_4xx"] == before + 1
    users = await client.get("/v1/stats/users", headers=admin_headers)
    assert users.json()["data"]["users"]["active_sessions"] == 2
    endpoints = (await client.get("/v1/stats/performance", headers=admin_headers)).json()
    assert any("/cams/{" in route for route in endpoints["data"]["performance"]["endpoints"])


async def test_stats_admin_only_and_shape(client, setup, monkeypatch):
    from app.services import stats_collector
    owner, _, admin, _ = setup
    monkeypatch.setattr(stats_collector, "get_stream_stats", lambda: {"active_streams": {"fmp4": 1}, "total_clients": 2})
    monkeypatch.setattr(stats_collector, "get_error_stats", lambda: {
        "errors_by_type": {}, "http_4xx": 1, "http_5xx": 0, "rtsp_failures": 0, "onvif_failures": 0})
    assert (await client.get("/v1/stats/streams", headers=bearer(await tok(owner)))).json()["code"] == "186"
    r = await client.get("/v1/stats/streams", headers=bearer(await tok(admin, "admin")))
    assert r.json()["code"] == "000"
    assert r.json()["data"] == {"streams": {"active_streams": {"fmp4": 1}, "total_clients": 2}}
    r = await client.get("/v1/stats/errors", headers=bearer(await tok(admin, "admin")))
    assert r.json()["data"]["errors"]["http_4xx"] == 1


async def test_stats_all_and_bad_period(client, setup, monkeypatch):
    from app.services import stats_collector
    _, _, admin, _ = setup
    h = bearer(await tok(admin, "admin"))
    full = {
        "system": {"cpu_percent": 1.0, "memory": {}, "disk": {}, "network": {}, "uptime_seconds": 1},
        "streams": {"active_streams": {}, "total_clients": 0},
        "cameras": {"total": 0, "enabled": 0, "disabled": 0, "onvif_enabled": 0, "ptz_enabled": 0, "recording_enabled": 0},
        "recordings": {"total_recordings": 0, "total_size_gb": 0.0, "total_size_bytes": 0},
        "motion": {"period_hours": 24, "total_events": 0, "events_by_object": {}, "avg_confidence": 0.0,
                   "license_plates_detected": 0, "top_cameras": []},
        "users": {"total_users": 0, "active_sessions": 0, "active_shares": 0},
        "errors": {"errors_by_type": {}, "http_4xx": 0, "http_5xx": 0, "rtsp_failures": 0, "onvif_failures": 0},
        "performance": {"endpoints": {}, "snapshots": {}},
    }

    async def fake_all(period_hours):
        return full

    monkeypatch.setattr(stats_collector, "get_all_stats", fake_all)
    r = await client.get("/v1/stats?period=12", headers=h)
    assert r.json()["code"] == "000" and set(r.json()["data"]) == set(full)
    r = await client.get("/v1/stats?period=999", headers=h)
    assert r.status_code == 400 and "period" in r.json()["error"]["query"]


class _StubSupervisor:
    def __init__(self, status):
        self._status = status

    def get_status(self):
        return self._status


_OLD_CAM_KEYS = {"total", "enabled", "disabled", "onvif_enabled", "ptz_enabled", "recording_enabled"}
_INGEST_KEYS = {"running", "state", "last_error", "restarts", "seconds_since_data",
                "uptime_seconds", "consumers", "has_init", "has_gop"}


async def test_stats_cameras_ingest_block(client, setup, monkeypatch):
    from app.core.config import settings
    from app.services.ingest import lifecycle
    _, _, admin, cam = setup
    secret = "rtsp://admin:S3cretPw@10.0.0.5:554/Streaming/1"
    status = {
        cam: {
            "state": "online", "subscribers": 2, "last_data_age": 0.5, "restarts": 3,
            "last_error": f"ffmpeg exited: Error opening {secret}", "bytes_in": 10,
            "has_init": True, "gop_fragments": 4, "gop_bytes": 99,
            "running": True, "pid": 4242, "uptime": 12.5, "next_planned_restart_in": 100.0,
        },
        999: {"state": "offline", "subscribers": 0, "last_data_age": None, "restarts": 0,
              "last_error": None, "has_init": False, "gop_fragments": 0, "running": False,
              "pid": None, "uptime": None},
    }
    monkeypatch.setattr(settings, "INGEST_ENABLED", True)
    monkeypatch.setattr(lifecycle, "_supervisor", _StubSupervisor(status))
    r = await client.get("/v1/stats/cameras", headers=bearer(await tok(admin, "admin")))
    assert r.json()["code"] == "000"
    cams = r.json()["data"]["cameras"]
    assert _OLD_CAM_KEYS <= set(cams) and cams["total"] == 1
    ing = cams["ingest"]
    assert set(ing) == {str(cam), "999"}
    one = ing[str(cam)]
    assert set(one) == _INGEST_KEYS
    assert one["last_error"] == "ffmpeg exited: Error opening <url>"
    assert one["running"] is True and one["state"] == "online" and one["restarts"] == 3
    assert one["seconds_since_data"] == 0.5 and one["uptime_seconds"] == 12.5
    assert one["consumers"] == 2 and one["has_init"] is True and one["has_gop"] is True
    idle = ing["999"]
    assert idle["seconds_since_data"] is None and idle["uptime_seconds"] is None
    assert idle["last_error"] is None and idle["has_gop"] is False and idle["running"] is False
    body = r.text
    for leak in ("S3cretPw", "admin:", "rtsp://", "4242", "10.0.0.5"):
        assert leak not in body


async def test_stats_cameras_ingest_disabled(client, setup, monkeypatch):
    from app.core.config import settings
    from app.services.ingest import lifecycle
    _, _, admin, _ = setup
    monkeypatch.setattr(settings, "INGEST_ENABLED", False)
    monkeypatch.setattr(lifecycle, "_supervisor", _StubSupervisor({1: {"state": "online"}}))
    r = await client.get("/v1/stats/cameras", headers=bearer(await tok(admin, "admin")))
    cams = r.json()["data"]["cameras"]
    assert cams["ingest"] is None
    assert cams == {"total": 1, "enabled": cams["enabled"], "disabled": cams["disabled"],
                    "onvif_enabled": 0, "ptz_enabled": 0, "recording_enabled": cams["recording_enabled"],
                    "ingest": None}
    # enabled but supervisor never started
    monkeypatch.setattr(settings, "INGEST_ENABLED", True)
    monkeypatch.setattr(lifecycle, "_supervisor", None)
    r = await client.get("/v1/stats/cameras", headers=bearer(await tok(admin, "admin")))
    assert r.json()["data"]["cameras"]["ingest"] is None


# ---------------- config ----------------
@pytest.fixture
def fv(tmp_path, monkeypatch):
    import json
    from app.services import frontend_version as f

    def _set(versions):
        path = tmp_path / "frontend_versions.json"
        path.write_text(json.dumps({"versions": versions}))
        monkeypatch.setattr(f, "_JSON_PATH", path)
        f.reset_cache_for_tests()

    yield _set
    f.reset_cache_for_tests()


async def test_config_endpoints(client, fv):
    from app.version import APP_VERSION

    fv({"v*.*.*-*": 0})
    r = await client.get("/v1/config/frontend")
    assert r.json()["code"] == "000" and "version" in r.json()["data"]["config"]
    r = await client.get("/v1/config/frontend/supported_streams")
    streams = r.json()["data"]["streams"]
    assert [s["format"] for s in streams] == ["fmp4"]
    r = await client.get("/v1/health")
    assert r.json()["data"] == {"status": "ok"}
    r = await client.get("/v1/version")
    assert r.json()["data"]["version"]["api"] == "v1"
    assert r.json()["data"]["version"]["app"] == APP_VERSION
    r = await client.get("/v1/config/frontend")
    assert r.json()["data"]["config"]["version"] == APP_VERSION


async def test_config_frontend_versions(client, fv):
    from app.version import APP_VERSION

    fv({"v*.*.*-*": 63 - 63 + 67, "v3.(0-4).*-*": 5, "v3.5.*-*": 0})
    r = await client.get("/v1/config?v=v3.5.1-Release")
    assert r.status_code == 200 and r.json()["code"] == "000"
    assert r.json()["data"]["config"]["version"] == "v3.5.1-Release"
    assert r.json()["data"]["config"]["actual_version"] == APP_VERSION
    # update available: data is returned
    r = await client.get("/v1/config?v=v3.2.0-Beta")
    assert r.status_code == 200 and r.json()["code"] == "384"
    assert r.json()["data"]["config"]["version"] == "v3.2.0-Beta"
    # update needed: no data
    r = await client.get("/v1/config?v=v1.0.0-Release")
    assert r.status_code == 403 and r.json()["code"] == "387" and r.json()["data"] == {}
    # missing v -> needed
    r = await client.get("/v1/config")
    assert r.status_code == 403 and r.json()["code"] == "387" and r.json()["data"] == {}
    # malformed v
    r = await client.get("/v1/config?v=1.2.3")
    assert r.status_code == 400 and r.json()["code"] == "059" and "v" in r.json()["error"]["query"]
    # no pattern matches -> needed
    fv({"v9.*.*-*": 0})
    r = await client.get("/v1/config?v=v3.5.1-Release")
    assert r.json()["code"] == "387"
    assert set(r.json()) == {"code", "code_detail", "error", "metadata", "data"}
