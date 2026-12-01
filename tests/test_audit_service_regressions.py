import time
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.core.errors import AppError
from app.models.connection import Connection
from app.services import custom_switch_http, switch_client, tuya_events, ufanet_media


async def test_tuya_cloud_rejects_unsuccessful_command(monkeypatch):
    class Client:
        send_commands = AsyncMock(return_value=False)

    monkeypatch.setattr(switch_client, "_tuya_cloud_client", AsyncMock(return_value=Client()))
    with pytest.raises(AppError, match="Tuya отклонила команду"):
        await switch_client._tuya_cloud_set_state({"device_id": "test-device"}, 1)


async def test_custom_switch_requires_the_requested_state(monkeypatch):
    reply = custom_switch_http.Reply(200, {}, b'{"active":0}')
    monkeypatch.setattr(custom_switch_http, "send", AsyncMock(return_value=reply))
    meta = {"on": {
        "request": {"method": "GET", "url": "https://switch.example/on"},
        "response": {"path": "json://body/active", "map": {"0": 0, "1": 1}},
    }}
    with pytest.raises(AppError, match="отличное от запрошенного"):
        await switch_client._custom_set_state(meta, 1, False)


async def test_tuya_routes_one_account_subscription_to_all_matching_connections(
    mk_user, sessionmaker_, monkeypatch,
):
    owner = await mk_user("pulsar@example.com")
    meta = {"access_id": "test-id", "access_secret": "test-secret", "endpoint": "eu"}
    async with sessionmaker_() as db:
        connections = [Connection(uid=owner, provider="tuya_cloud", name=name, meta=meta,
                                  enabled=1, added_at=1, updated_at=1) for name in ("first", "second")]
        db.add_all(connections)
        await db.commit()
        connection_ids = {row.id for row in connections}
    monkeypatch.setattr(tuya_events, "AsyncSessionLocal", sessionmaker_)
    monkeypatch.setattr(tuya_events, "_consumers", {})
    monkeypatch.setattr(tuya_events, "_consumer_connections", {})
    consumer = AsyncMock()
    report = AsyncMock()
    monkeypatch.setattr(tuya_events, "_run_consumer", consumer)
    monkeypatch.setattr(tuya_events, "_apply_dp_report", report)
    try:
        await tuya_events._reconcile_consumers()
        config, = tuya_events._consumers
        await tuya_events._consumers[config]
        consumer.assert_awaited_once_with(config)
        await tuya_events._make_handler(config)({"devId": "test-device", "status": []})
        assert {call.args[0] for call in report.await_args_list} == connection_ids
    finally:
        await tuya_events.stop_all()


def test_ufanet_archive_token_outlasts_live_token(monkeypatch):
    monkeypatch.setattr(settings, "JWT_SECRET_SHARE", "test-media-secret")
    host = "archive.ufanet.ru"
    url = f"https://{host}/segment.ts"
    scope = "archive:100:7200"
    token = ufanet_media.seal_resource(4, url, host, scope)
    later = time.time() + 3700
    monkeypatch.setattr(time, "time", lambda: later)
    with pytest.raises(ValueError):
        ufanet_media.open_resource(token, 4, scope)
    assert ufanet_media.open_resource(token, 4, scope, ttl=7200 + 3600) == (url, host)
