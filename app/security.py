from __future__ import annotations

import hmac
import math
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from app.config import Settings

MIN_API_KEY_LENGTH = 24
MAX_BODY_BYTES = 64 * 1024
HEALTH_CACHE_SECONDS = 10.0
AUTH_FAILURES_PER_MINUTE = 10
WINDOW_SECONDS = 60.0
MAX_TRACKED_CLIENTS = 5000

PUBLIC_PATHS = {"/", "/health", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}
LOOPBACK = {"127.0.0.1", "::1"}


class RateLimiter:
    """Ventana deslizante de un minuto por cliente, en memoria."""

    def __init__(self, limit: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = limit
        self.clock = clock
        self._hits: dict[str, deque[float]] = {}

    def _window(self, client: str) -> deque[float]:
        now = self.clock()
        hits = self._hits.get(client)
        if hits is None:
            if len(self._hits) >= MAX_TRACKED_CLIENTS:
                self._hits = {
                    key: value
                    for key, value in self._hits.items()
                    if value and now - value[-1] < WINDOW_SECONDS
                }
                if len(self._hits) >= MAX_TRACKED_CLIENTS:
                    self._hits.pop(next(iter(self._hits)))
            hits = self._hits[client] = deque()
        while hits and now - hits[0] >= WINDOW_SECONDS:
            hits.popleft()
        return hits

    def retry_after(self, client: str) -> int:
        """Segundos de espera si el cliente agotó su cupo; 0 si puede seguir."""
        hits = self._window(client)
        if len(hits) < self.limit:
            return 0
        return max(1, math.ceil(WINDOW_SECONDS - (self.clock() - hits[0])))

    def record(self, client: str) -> None:
        self._window(client).append(self.clock())


def is_public_path(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith("/static/")


def client_id(peer: str | None, forwarded: str | None) -> str:
    """Confía en CF-Connecting-IP solo si el pedido llega desde el túnel local."""
    peer = peer or "unknown"
    if peer in LOOPBACK and forwarded:
        return forwarded.strip()[:64]
    return peer


def public_model_name(model: str) -> str:
    """Quita la ruta del servidor: /home/user/models/x.gguf -> x."""
    name = model.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or model
    return name[:-5] if name.lower().endswith(".gguf") else name


def public_health(report: dict[str, Any]) -> dict[str, Any]:
    hosts = [
        {key: item[key] for key in ("host", "reachable", "backend") if key in item}
        for item in report.get("hosts", [])
    ]
    return {"reachable": bool(report.get("reachable")), "hosts": hosts}


class PublicGuard:
    def __init__(self, settings: Settings, clock: Callable[[], float] = time.monotonic) -> None:
        self.enabled = settings.public_mode
        self._api_key = settings.api_key.get_secret_value().strip().encode()
        if self.enabled and len(self._api_key) < MIN_API_KEY_LENGTH:
            raise RuntimeError(
                f"PUBLIC_MODE=true requiere una API_KEY de al menos {MIN_API_KEY_LENGTH} caracteres."
            )
        self.max_concurrent = settings.max_concurrent_briefs
        self.deadline = settings.request_deadline_seconds
        self.job_deadline = settings.job_deadline_seconds
        self.briefs = RateLimiter(settings.rate_limit_per_minute, clock)
        self.auth_failures = RateLimiter(AUTH_FAILURES_PER_MINUTE, clock)
        self.in_flight = 0
        self._clock = clock
        self._health: tuple[float, dict[str, Any]] | None = None

    def accepts(self, candidate: str | None) -> bool:
        return bool(candidate) and hmac.compare_digest(candidate.encode(), self._api_key)

    async def health(self, fetch: Callable[[], Any]) -> dict[str, Any]:
        now = self._clock()
        if self._health and now - self._health[0] < HEALTH_CACHE_SECONDS:
            return self._health[1]
        report = public_health(await fetch())
        self._health = (now, report)
        return report
