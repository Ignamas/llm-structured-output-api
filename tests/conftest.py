from dataclasses import dataclass, field

import pytest

from app.config import settings
from app.ollama import ModelReply, ModelTarget, OllamaError
from app.schemas import BRIEF_JSON_SCHEMA


@pytest.fixture(autouse=True)
def local_mode(monkeypatch):
    """Los tests no dependen del PUBLIC_MODE configurado en el .env de la máquina."""
    monkeypatch.setattr(settings, "public_mode", False)


VALID_BRIEF = {
    "title": "Listado de cobranzas lento",
    "summary": "La grilla de facturas abiertas tarda más de 8 segundos y a veces cuelga el navegador.",
    "priority": "high",
    "systems": ["Angular", "PostgreSQL"],
    "requirements": [
        {
            "id": "R1",
            "statement": "El listado tiene que cargar en menos de 2 segundos con paginado de a 50.",
            "kind": "non_functional",
        }
    ],
    "risks": [
        {
            "statement": "El índice actual de PostgreSQL puede no alcanzar para el nuevo filtro.",
            "severity": "medium",
        }
    ],
    "open_questions": ["¿Hace falta una vista o alcanza con un índice?"],
    "confidence": 0.72,
}


@dataclass
class FakeClient:
    replies: list[str | Exception]
    target: ModelTarget = field(
        default_factory=lambda: ModelTarget(
            url="http://model.test",
            model="qwen2.5:7b",
            host="primario",
            backend="openai",
        )
    )
    calls: int = 0

    async def resolve(self) -> ModelTarget:
        return self.target

    async def chat(self, target, messages, schema) -> ModelReply:
        assert schema == BRIEF_JSON_SCHEMA
        self.calls += 1
        if not self.replies:
            raise OllamaError("sin respuestas de prueba")
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return ModelReply(
            content=item,
            model=target.model,
            host=target.host,
            prompt_tokens=11,
            completion_tokens=22,
        )

    async def health(self) -> dict:
        return {"reachable": True, "hosts": []}
