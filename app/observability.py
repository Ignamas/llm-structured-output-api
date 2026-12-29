from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            payload.update(fields)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def log_event(logger: logging.Logger, event: str, **fields: Any) -> None:
    logger.info(event, extra={"fields": {"event": event, **fields}})


def percentile(samples: list[float], pct: float) -> float | None:
    if not samples:
        return None
    ordered = sorted(samples)
    if len(ordered) == 1:
        return round(ordered[0], 1)
    rank = (len(ordered) - 1) * pct
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    weight = rank - low
    value = ordered[low] * (1 - weight) + ordered[high] * weight
    return round(value, 1)


class MetricsRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.requests_total = 0
        self.success_total = 0
        self.failure_total = 0
        self.retries_total = 0
        self.validation_failures_total = 0
        self.transport_failures_total = 0
        self.prompt_tokens_total = 0
        self.completion_tokens_total = 0
        self._latencies_ms: deque[float] = deque(maxlen=200)
        self._traces: deque[dict[str, Any]] = deque(maxlen=30)

    def record_attempt(self, *, retried: bool, outcome: str) -> None:
        with self._lock:
            if retried:
                self.retries_total += 1
            if outcome == "validation_failed":
                self.validation_failures_total += 1
            elif outcome == "transport_failed":
                self.transport_failures_total += 1

    def record_request(
        self,
        *,
        ok: bool,
        latency_ms: float,
        prompt_tokens: int,
        completion_tokens: int,
        trace: dict[str, Any],
    ) -> None:
        with self._lock:
            self.requests_total += 1
            if ok:
                self.success_total += 1
            else:
                self.failure_total += 1
            self.prompt_tokens_total += prompt_tokens
            self.completion_tokens_total += completion_tokens
            self._latencies_ms.append(latency_ms)
            self._traces.appendleft(trace)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            latencies = list(self._latencies_ms)
            return {
                "requests_total": self.requests_total,
                "success_total": self.success_total,
                "failure_total": self.failure_total,
                "retries_total": self.retries_total,
                "validation_failures_total": self.validation_failures_total,
                "transport_failures_total": self.transport_failures_total,
                "prompt_tokens_total": self.prompt_tokens_total,
                "completion_tokens_total": self.completion_tokens_total,
                "latency_ms_p50": percentile(latencies, 0.50),
                "latency_ms_p95": percentile(latencies, 0.95),
                "window": len(latencies),
            }

    def traces(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._traces)


metrics = MetricsRegistry()


class Timer:
    def __init__(self) -> None:
        self.started = time.perf_counter()

    def ms(self) -> int:
        return int((time.perf_counter() - self.started) * 1000)
