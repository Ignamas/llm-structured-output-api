import json

import pytest

from app.config import Settings
from app.extractor import BriefExtractor, ExtractionFailed, extract_json_object, normalize_payload
from app.ollama import OllamaError
from tests.conftest import VALID_BRIEF, FakeClient


def settings() -> Settings:
    return Settings(max_attempts=3, ollama_timeout_seconds=5)


async def no_sleep(_: float) -> None:
    return None


def test_normalize_payload_converts_percent_confidence() -> None:
    payload = normalize_payload({**VALID_BRIEF, "confidence": 85})
    assert payload["confidence"] == 0.85
    assert normalize_payload(VALID_BRIEF)["confidence"] == 0.72


def test_extract_json_object_strips_fences_and_think_tags() -> None:
    raw = "<think>no</think>\n```json\n{\"ok\": true}\n```"
    assert extract_json_object(raw) == {"ok": True}


@pytest.mark.asyncio
async def test_accepts_valid_brief_on_first_attempt() -> None:
    client = FakeClient(replies=[json.dumps(VALID_BRIEF)])
    extractor = BriefExtractor(client, settings(), sleeper=no_sleep)
    brief, target, attempts, prompt_tokens, completion_tokens = await extractor.extract(
        "Necesito paginar el listado de cobranzas porque hoy tarda demasiado.",
        "req1",
    )
    assert brief.title.startswith("Listado")
    assert target.model == "qwen2.5:7b"
    assert len(attempts) == 1
    assert attempts[0].outcome == "accepted"
    assert prompt_tokens == 11
    assert completion_tokens == 22


@pytest.mark.asyncio
async def test_accepts_percent_confidence_without_retry() -> None:
    client = FakeClient(replies=[json.dumps({**VALID_BRIEF, "confidence": 85})])
    extractor = BriefExtractor(client, settings(), sleeper=no_sleep)
    brief, _, attempts, _, _ = await extractor.extract(
        "Necesito paginar el listado de cobranzas porque hoy tarda demasiado.",
        "req-percent",
    )
    assert brief.confidence == 0.85
    assert len(attempts) == 1


@pytest.mark.asyncio
async def test_retries_when_schema_fails_then_accepts() -> None:
    broken = json.dumps({**VALID_BRIEF, "priority": "urgente", "extra": True})
    client = FakeClient(replies=[broken, json.dumps(VALID_BRIEF)])
    extractor = BriefExtractor(client, settings(), sleeper=no_sleep)
    brief, _, attempts, _, _ = await extractor.extract(
        "Necesito paginar el listado de cobranzas porque hoy tarda demasiado.",
        "req2",
    )
    assert brief.priority.value == "high"
    assert [item.outcome for item in attempts] == ["validation_failed", "accepted"]
    assert client.calls == 2


@pytest.mark.asyncio
async def test_retries_transport_error_then_succeeds() -> None:
    client = FakeClient(replies=[OllamaError("timeout"), json.dumps(VALID_BRIEF)])
    extractor = BriefExtractor(client, settings(), sleeper=no_sleep)
    _, _, attempts, _, _ = await extractor.extract(
        "Necesito paginar el listado de cobranzas porque hoy tarda demasiado.",
        "req3",
    )
    assert [item.outcome for item in attempts] == ["transport_failed", "accepted"]


@pytest.mark.asyncio
async def test_fails_closed_after_invalid_retries() -> None:
    client = FakeClient(replies=["no es json", "{}", "[]"])
    extractor = BriefExtractor(client, settings(), sleeper=no_sleep)
    with pytest.raises(ExtractionFailed) as caught:
        await extractor.extract(
            "Necesito paginar el listado de cobranzas porque hoy tarda demasiado.",
            "req4",
        )
    assert caught.value.code == "schema_validation_failed"
    assert caught.value.status_code == 502
    assert len(caught.value.attempts) == 3
