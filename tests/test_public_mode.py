import asyncio
import json
import time
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.extractor import BriefExtractor
from app.main import app
from app.ollama import ModelTarget, OllamaError
from app.security import PublicGuard, RateLimiter, client_id, public_model_name
from tests.conftest import VALID_BRIEF, FakeClient

KEY = "clave-de-prueba-0123456789abcdef"
AUTH = {"X-API-Key": KEY}
NOTE = {"text": "Necesito paginar el listado de cobranzas porque hoy tarda demasiado."}
MODEL_PATH = "/home/demo/models/modelo-demo.gguf"


async def _instant(_: float) -> None:
    return None


def make_settings(**overrides) -> Settings:
    values = {"public_mode": True, "api_key": KEY, "max_attempts": 2, **overrides}
    return Settings(_env_file=None, **values)


def make_fake(replies=None) -> FakeClient:
    target = ModelTarget(url="http://10.0.0.5:11434", model=MODEL_PATH, host="primario")
    return FakeClient(replies=replies if replies is not None else [json.dumps(VALID_BRIEF)] * 5, target=target)


@contextmanager
def public_client(fake: FakeClient, **overrides):
    settings = make_settings(**overrides)
    with TestClient(app) as client:
        app.state.guard = PublicGuard(settings)
        app.state.extractor = BriefExtractor(fake, settings, sleeper=_instant)
        app.state.llm = fake
        yield client


def test_public_mode_requires_strong_key() -> None:
    with pytest.raises(RuntimeError):
        PublicGuard(make_settings(api_key="corta"))


def test_protected_routes_need_key() -> None:
    with public_client(make_fake()) as client:
        page = client.get("/").text
        assert '<form id="access" class="panel access">' in page
        assert 'id="workspace" hidden' in page
        assert 'id="observability" hidden' in page
        assert client.get("/static/app.js").status_code == 200
        for path in ("/metrics", "/v1/traces", "/v1/schema"):
            assert client.get(path).status_code == 401
            assert client.get(path, headers=AUTH).status_code == 200
        assert client.post("/v1/briefs", json=NOTE, headers={"X-API-Key": "otra"}).status_code == 401


def test_repeated_bad_keys_are_throttled() -> None:
    with public_client(make_fake()) as client:
        for _ in range(10):
            assert client.get("/metrics", headers={"X-API-Key": "otra"}).status_code == 401
        assert client.get("/metrics", headers={"X-API-Key": "otra"}).status_code == 429


def test_health_hides_internal_details() -> None:
    fake = make_fake()

    async def health():
        return {
            "reachable": True,
            "hosts": [{"host": "primario", "url": "http://10.0.0.5:11434", "reachable": True,
                       "backend": "openai", "models": [MODEL_PATH]}],
        }

    fake.health = health
    with public_client(fake) as client:
        response = client.get("/health")
    assert response.json()["auth_required"] is True
    assert "10.0.0.5" not in response.text
    assert "/home/demo" not in response.text


def test_brief_and_traces_hide_private_data() -> None:
    with public_client(make_fake()) as client:
        response = client.post("/v1/briefs", json=NOTE, headers={**AUTH, "X-Request-Id": "elegido"})
        traces = client.get("/v1/traces", headers=AUTH).json()["items"]
    assert response.status_code == 200
    meta = response.json()["meta"]
    assert meta["model"] == "modelo-demo"
    assert meta["request_id"] != "elegido"
    assert "title" not in traces[0]


def test_unavailable_model_hides_url() -> None:
    fake = make_fake()

    async def resolve():
        raise OllamaError("No se pudo consultar http://10.0.0.5:11434/v1/models")

    fake.resolve = resolve
    with public_client(fake) as client:
        response = client.post("/v1/briefs", json=NOTE, headers=AUTH)
    assert response.status_code == 503
    assert "10.0.0.5" not in response.text


def test_rate_limit() -> None:
    with public_client(make_fake(), rate_limit_per_minute=1) as client:
        assert client.post("/v1/briefs", json=NOTE, headers=AUTH).status_code == 200
        response = client.post("/v1/briefs", json=NOTE, headers=AUTH)
    assert response.status_code == 429
    assert response.json()["error"] == "rate_limited"
    assert int(response.headers["retry-after"]) > 0


def test_busy_model_is_rejected() -> None:
    with public_client(make_fake()) as client:
        app.state.guard.in_flight = 1
        response = client.post("/v1/briefs", json=NOTE, headers=AUTH)
    assert response.status_code == 429
    assert response.json()["error"] == "model_busy"


def test_deadline_releases_slot() -> None:
    fake = make_fake()

    async def slow(*_):
        await asyncio.sleep(5)

    fake.chat = slow
    with public_client(fake, request_deadline_seconds=0.05) as client:
        response = client.post("/v1/briefs", json=NOTE, headers=AUTH)
        assert app.state.guard.in_flight == 0
    assert response.status_code == 504
    assert response.json()["error"] == "deadline_exceeded"


def wait_job(client: TestClient, location: str) -> dict:
    for _ in range(200):
        body = client.get(location, headers=AUTH).json()
        if body["status"] == "done":
            return body
        time.sleep(0.01)
    raise AssertionError("el trabajo no terminó")


def test_job_outlives_sync_deadline() -> None:
    fake = make_fake()
    original = fake.chat

    async def delayed(*args):
        await asyncio.sleep(0.2)
        return await original(*args)

    fake.chat = delayed
    with public_client(fake, request_deadline_seconds=0.05) as client:
        created = client.post("/v1/jobs", json=NOTE, headers=AUTH)
        assert created.status_code == 202
        location = created.headers["location"]
        assert client.get(location).status_code == 401
        assert client.post("/v1/jobs", json=NOTE, headers=AUTH).json()["error"] == "model_busy"
        body = wait_job(client, location)
        assert app.state.guard.in_flight == 0
        assert client.get("/v1/jobs/nope", headers=AUTH).status_code == 404
    assert body["status_code"] == 200
    assert body["result"]["meta"]["model"] == "modelo-demo"


def test_job_deadline() -> None:
    fake = make_fake()

    async def slow(*_):
        await asyncio.sleep(5)

    fake.chat = slow
    with public_client(fake, job_deadline_seconds=0.05) as client:
        created = client.post("/v1/jobs", json=NOTE, headers=AUTH)
        body = wait_job(client, created.headers["location"])
        assert app.state.guard.in_flight == 0
    assert body["status_code"] == 504


def test_oversized_body_is_rejected() -> None:
    with public_client(make_fake()) as client:
        response = client.post("/v1/briefs", json={"text": "a" * 70000}, headers=AUTH)
    assert response.status_code == 413


def test_rate_limiter_window_expires() -> None:
    now = [0.0]
    limiter = RateLimiter(1, clock=lambda: now[0])
    limiter.record("a")
    assert limiter.retry_after("a") == 60
    assert limiter.retry_after("b") == 0
    now[0] = 60.0
    assert limiter.retry_after("a") == 0


def test_forwarded_ip_only_trusted_from_loopback() -> None:
    assert client_id("127.0.0.1", "203.0.113.9") == "203.0.113.9"
    assert client_id("198.51.100.2", "203.0.113.9") == "198.51.100.2"


def test_public_model_name() -> None:
    assert public_model_name(MODEL_PATH) == "modelo-demo"
    assert public_model_name("qwen2.5:7b") == "qwen2.5:7b"
