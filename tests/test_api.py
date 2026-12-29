import json

from fastapi.testclient import TestClient

from app.config import Settings
from app.extractor import BriefExtractor
from app.main import app
from tests.conftest import VALID_BRIEF, FakeClient


def make_client(fake: FakeClient) -> TestClient:
    client = TestClient(app)
    client.__enter__()
    app.state.extractor = BriefExtractor(fake, Settings(max_attempts=3), sleeper=_instant)
    app.state.ollama = fake
    return client


async def _instant(_: float) -> None:
    return None


def test_rejects_short_text() -> None:
    with TestClient(app) as client:
        response = client.post("/v1/briefs", json={"text": "corto"})
    assert response.status_code == 422


def test_returns_validated_brief() -> None:
    fake = FakeClient(replies=[json.dumps(VALID_BRIEF)])
    client = make_client(fake)
    try:
        response = client.post(
            "/v1/briefs",
            json={"text": "Necesito paginar el listado de cobranzas porque hoy tarda demasiado."},
        )
    finally:
        client.__exit__(None, None, None)
    assert response.status_code == 200
    body = response.json()
    assert body["data"]["priority"] == "high"
    assert body["meta"]["attempts"] == 1
    assert body["meta"]["prompt_tokens"] == 11
    assert response.headers["x-request-id"]


def test_metrics_and_schema_are_exposed() -> None:
    with TestClient(app) as client:
        metrics = client.get("/metrics")
        schema = client.get("/v1/schema")
    assert metrics.status_code == 200
    assert "requests_total" in metrics.json()
    assert schema.status_code == 200
    assert "requirements" in schema.json()["properties"]
