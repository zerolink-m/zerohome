"""CursedMiddleware: request id/duration/version headers, global rate limit, OPTIONS,
last-resort 201 for unhandled exceptions. Pure ASGI (streaming-safe)."""
from __future__ import annotations

import logging
import time

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core import codes
from app.core.context import new_request_id, request_id_var, started_var, warnings_var
from app.core.errors import AppError, error_response
from app.core.introspection import options_headers, options_info, route_info
from app.core.rate_limit import check_global
from app.core.response import CURSED_ENVELOPE_MARKER, CURSED_VERSION, respond, success
from app.services import stats_collector

log = logging.getLogger(__name__)
access_log = logging.getLogger("app.http")
_HTTP_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})


class CursedMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        rid = new_request_id()
        request_token = request_id_var.set(rid)
        started = time.perf_counter()
        started_token = started_var.set(started)
        warnings_token = warnings_var.set(None)
        extra: dict[str, str] = {}
        state = {"started": False}
        hls_active = False

        async def send_wrapper(message: Message) -> None:
            nonlocal hls_active
            if message["type"] == "http.response.start":
                state["started"] = True
                headers = MutableHeaders(raw=message["headers"])
                headers["cursed-version"] = CURSED_VERSION
                elapsed = time.perf_counter() - started
                headers["cursed-duration"] = f"{elapsed:.3f}"
                headers["cursed-request-id"] = rid
                status = message["status"]
                no_body = scope["method"] == "HEAD" or status in (204, 304)
                is_cursed_envelope = headers.get(CURSED_ENVELOPE_MARKER) == "1"
                if CURSED_ENVELOPE_MARKER in headers:
                    del headers[CURSED_ENVELOPE_MARKER]
                if is_cursed_envelope and not no_body:
                    # The marker is set only by the shared CursedJSON response builder.
                    if "cursed-code" in headers:
                        del headers["cursed-code"]
                else:
                    route = scope.get("route")
                    if route is not None and "streaming" in route_info(route)["functions"]:
                        code = codes.STREAMING
                    else:
                        code = codes.code_for_http_status(status)
                    headers["cursed-code"] = code
                for k, v in extra.items():
                    if k not in headers:
                        headers[k] = v
                route = scope.get("route")
                path = getattr(route, "path", "unmatched")
                method = scope["method"] if scope["method"] in _HTTP_METHODS else "OTHER"
                level = logging.INFO
                if status >= 500:
                    level = logging.ERROR
                elif path == "/v1/health" and 200 <= status < 300:
                    level = logging.DEBUG
                access_log.log(
                    level, "%s %s status=%d duration_ms=%.1f", method, path, status, elapsed * 1000,
                    extra={"request_id": rid},
                )
                stats_collector.record_request_time(f"{method} {path}", elapsed)
                if status >= 400:
                    stats_collector.record_error(f"HTTP {status}", status)
                if status in (200, 206) and "/hls/" in path:
                    stats_collector.record_stream_active("hls")
                    hls_active = True
                if route is not None and getattr(route, "deprecated", False):
                    headers["cursed-deprecation"] = "true"
            await send(message)

        request = Request(scope, receive)
        try:
            try:
                extra.update(await check_global(request))
            except AppError as exc:
                await error_response(exc)(scope, receive, send_wrapper)
                return

            if scope["method"] == "OPTIONS":
                has_contract = getattr(scope["app"].state, "cursed_has_contract", None)
                if has_contract and has_contract(scope["path"]):
                    await self.app(scope, receive, send_wrapper)
                    return
                info = options_info(scope)
                if info is None:
                    exc = AppError(codes.ROUTE_NOT_FOUND, "Route not found")
                    await error_response(exc)(scope, receive, send_wrapper)
                    return
                resp = success({"endpoint": {
                    "path": scope["path"],
                    "methods": info["methods"],
                    "supported_functions": info["functions"],
                }}, headers=options_headers(info))
                await resp(scope, receive, send_wrapper)
                return

            await self.app(scope, receive, send_wrapper)
        except Exception:  # noqa: BLE001 - last resort, see docstring
            path = getattr(scope.get("route"), "path", "unmatched")
            log.exception("unhandled exception on %s %s", scope.get("method"), path)
            if state["started"]:
                raise
            await respond(
                codes.SERVER_ERROR, error={"error": "Internal server error"},
            )(scope, receive, send_wrapper)
        finally:
            warnings_var.reset(warnings_token)
            started_var.reset(started_token)
            request_id_var.reset(request_token)
            if hls_active:
                stats_collector.record_stream_inactive("hls")
