from __future__ import annotations

import asyncio
import logging
import time
from types import SimpleNamespace

from app.core.performance import measure_operation, record_duration
from starlette.requests import Request
from starlette.responses import Response


def test_duration_measurement_keeps_only_allowlisted_fields(caplog):
    caplog.set_level(logging.INFO, logger="app.performance")
    started_at = time.perf_counter()

    elapsed = record_duration(
        "test.operation",
        started_at,
        measurements={
            "bytes": 128,
            "pages": 2,
            "patient_name": "Sensitive Example",
            "signed_url": "https://private.invalid/token",
        },
    )

    assert elapsed >= 0
    assert "operation=test.operation" in caplog.text
    assert "bytes=128" in caplog.text
    assert "pages=2" in caplog.text
    assert "Sensitive Example" not in caplog.text
    assert "private.invalid" not in caplog.text


def test_measure_operation_records_success_and_failure_without_arguments(caplog):
    caplog.set_level(logging.INFO, logger="app.performance")

    @measure_operation("test.sync")
    def successful(secret: str) -> bytes:
        return secret.encode()

    @measure_operation("test.failure")
    def failing(secret: str) -> None:
        raise ValueError(secret)

    assert successful("private clinical content") == b"private clinical content"
    try:
        failing("private clinical content")
    except ValueError:
        pass

    assert "operation=test.sync" in caplog.text
    assert "bytes=24" in caplog.text
    assert "operation=test.failure" in caplog.text
    assert "error:ValueError" in caplog.text
    assert "private clinical content" not in caplog.text


def test_measure_operation_supports_async_endpoints(caplog):
    caplog.set_level(logging.INFO, logger="app.performance")

    @measure_operation("test.async")
    async def endpoint() -> str:
        return "ok"

    assert asyncio.run(endpoint()) == "ok"
    assert "operation=test.async" in caplog.text


def test_api_request_log_uses_route_template_and_safe_request_id(caplog):
    from app.main import request_performance_middleware

    caplog.set_level(logging.DEBUG, logger="app.performance")

    async def exercise_middleware():
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": "GET", "scheme": "http", "path": "/",
            "raw_path": b"/", "query_string": b"patient_name=private-clinical-value",
            "root_path": "", "headers": [(b"x-request-id", b"bad request id")],
            "client": ("testclient", 1), "server": ("testserver", 80),
            "route": SimpleNamespace(path="/"),
        }
        request = Request(scope)

        async def call_next(_request):
            record_duration("test.middleware_child", time.perf_counter())
            return Response(status_code=200)

        return await request_performance_middleware(request, call_next)

    response = asyncio.run(exercise_middleware())

    assert response.status_code == 200
    assert response.headers.get("X-Request-ID")
    assert "api_request method=GET route=/ status_code=200" in caplog.text
    assert "operation=test.middleware_child" in caplog.text
    assert f"request_id={response.headers['X-Request-ID']}" in caplog.text
    assert "private-clinical-value" not in caplog.text
    assert "bad request id" not in caplog.text
