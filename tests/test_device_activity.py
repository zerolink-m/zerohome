from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.deps.auth import AccessContext
from app.models.cams import Cam
from app.services import device_activity


async def test_hls_records_new_viewing_episodes_not_repeated_segments(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(device_activity, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(device_activity, "_hls_viewers", OrderedDict())
    record = AsyncMock(return_value=True)
    monkeypatch.setattr(device_activity, "_record", record)
    ctx = AccessContext(payload=SimpleNamespace(uid=9, sid=5), share=None)
    await device_activity.hls_watched(1, ctx)
    for seconds in (10, 20, 40):
        now[0] = seconds
        await device_activity.hls_watched(1, ctx)
    record.assert_awaited_once_with(Cam, "last_watched", 1, 9)
    now[0] += 31
    await device_activity.hls_watched(1, ctx)
    assert record.await_count == 2
