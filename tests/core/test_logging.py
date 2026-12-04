import io
import logging

import pytest

from app.core.logging import ConsoleFormatter, RepeatedWarnings


@pytest.mark.asyncio
async def test_http_log_correlates_request_without_exposing_url_values(c, monkeypatch):
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(ConsoleFormatter())
    logger = logging.getLogger("app.http")
    monkeypatch.setattr(logger, "handlers", [handler])
    monkeypatch.setattr(logger, "level", logging.DEBUG)

    response = await c.get("/t/need/123?flag=1&token=private")
    assert response.status_code == 200
    await c.get("/v1/health")

    request, health = output.getvalue().splitlines()
    assert "Z INFO     http GET /t/need/{n} status=200 duration_ms=" in request
    assert request.endswith(f"request_id={response.headers['cursed-request-id']}")
    assert "private" not in request and "/t/need/123" not in request
    assert "Z DEBUG    http GET /v1/health status=200" in health


def test_repeated_warnings_report_counts_and_reset_after_recovery(monkeypatch, caplog):
    clock = iter((0, 1, 2, 60, 61, 62))
    monkeypatch.setattr("app.core.logging.monotonic", lambda: next(clock))
    warnings = RepeatedWarnings(logging.getLogger("test.repeated_warnings"))

    for _ in range(5):
        warnings.warn(10, "Connection unavailable cam=%d", 10)
    assert warnings.clear(10) == 1
    warnings.warn(10, "Connection unavailable cam=%d", 10)

    assert caplog.messages == [
        "Connection unavailable cam=10",
        "Connection unavailable cam=10 repeats=3",
        "Connection unavailable cam=10",
    ]
