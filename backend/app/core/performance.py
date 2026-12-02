"""Small, privacy-safe performance measurements for application operations."""

from __future__ import annotations

import logging
import inspect
import time
from collections.abc import Mapping
from contextvars import ContextVar, Token
from functools import wraps
from typing import Any, Callable, TypeVar


logger = logging.getLogger("app.performance")
F = TypeVar("F", bound=Callable[..., Any])
request_id_context: ContextVar[str] = ContextVar("performance_request_id", default="-")


def set_request_id(request_id: str) -> Token[str]:
    return request_id_context.set(request_id)


def reset_request_id(token: Token[str]) -> None:
    request_id_context.reset(token)


def record_duration(
    operation: str,
    started_at: float,
    *,
    outcome: str = "success",
    measurements: Mapping[str, int | float | str] | None = None,
) -> float:
    """Log a bounded set of caller-supplied, non-sensitive measurements."""
    duration_ms = max(0.0, (time.perf_counter() - started_at) * 1000)
    fields = " ".join(
        f"{key}={value}"
        for key, value in (measurements or {}).items()
        if key in {"pages", "bytes", "ocr_pages", "status_code"}
        and isinstance(value, (int, float, str))
        and not isinstance(value, bool)
    )
    logger.info(
        "performance operation=%s duration_ms=%.2f outcome=%s request_id=%s%s",
        operation,
        duration_ms,
        outcome,
        request_id_context.get(),
        f" {fields}" if fields else "",
    )
    return duration_ms


def measure_operation(operation: str) -> Callable[[F], F]:
    """Measure a synchronous operation without logging arguments or exception text."""
    def decorate(function: F) -> F:
        if inspect.iscoroutinefunction(function):
            @wraps(function)
            async def measured_async(*args: Any, **kwargs: Any) -> Any:
                started_at = time.perf_counter()
                try:
                    result = await function(*args, **kwargs)
                except Exception as exc:
                    record_duration(operation, started_at, outcome=f"error:{type(exc).__name__}")
                    raise
                record_duration(operation, started_at)
                return result

            return measured_async  # type: ignore[return-value]

        @wraps(function)
        def measured(*args: Any, **kwargs: Any) -> Any:
            started_at = time.perf_counter()
            try:
                result = function(*args, **kwargs)
            except Exception as exc:
                record_duration(
                    operation,
                    started_at,
                    outcome=f"error:{type(exc).__name__}",
                )
                raise
            measurements = {"bytes": len(result)} if isinstance(result, bytes) else None
            result_status = getattr(result, "status", None)
            outcome = result_status if result_status in {
                "success", "partial", "error", "empty", "unsupported", "corrupted", "timeout"
            } else "success"
            record_duration(operation, started_at, outcome=outcome, measurements=measurements)
            return result

        return measured  # type: ignore[return-value]
    return decorate
