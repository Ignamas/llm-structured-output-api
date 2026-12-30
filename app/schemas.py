from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Priority(str, Enum):
    low = "low"
    medium = "medium"
    high = "high"
    critical = "critical"


class RequirementKind(str, Enum):
    functional = "functional"
    non_functional = "non_functional"
    constraint = "constraint"


class Requirement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=12)
    statement: str = Field(min_length=8, max_length=280)
    kind: RequirementKind

    @field_validator("id", "statement")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()


class Risk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement: str = Field(min_length=8, max_length=280)
    severity: Priority

    @field_validator("statement")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()


class TechnicalBrief(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3, max_length=120)
    summary: str = Field(min_length=12, max_length=900)
    priority: Priority
    systems: list[str] = Field(default_factory=list, max_length=8)
    requirements: list[Requirement] = Field(min_length=1, max_length=12)
    risks: list[Risk] = Field(default_factory=list, max_length=8)
    open_questions: list[str] = Field(default_factory=list, max_length=8)
    confidence: float = Field(ge=0, le=1)

    @field_validator("title", "summary")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("systems", "open_questions")
    @classmethod
    def strip_items(cls, values: list[str]) -> list[str]:
        cleaned = [item.strip() for item in values if item and item.strip()]
        if any(len(item) < 2 for item in cleaned):
            raise ValueError("cada ítem tiene que tener al menos 2 caracteres")
        return cleaned


class BriefRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=20, max_length=8000)

    @field_validator("text")
    @classmethod
    def strip_text(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 20:
            raise ValueError("el texto tiene que tener al menos 20 caracteres")
        return cleaned


class AttemptTrace(BaseModel):
    attempt: int
    model: str
    host: str
    latency_ms: int
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    outcome: str
    detail: str | None = None


class BriefMeta(BaseModel):
    request_id: str
    model: str
    host: str
    attempts: int
    latency_ms: int
    prompt_tokens: int
    completion_tokens: int
    retried: bool


class BriefResponse(BaseModel):
    data: TechnicalBrief
    meta: BriefMeta


BRIEF_JSON_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "title",
        "summary",
        "priority",
        "systems",
        "requirements",
        "risks",
        "open_questions",
        "confidence",
    ],
    "properties": {
        "title": {"type": "string", "minLength": 3, "maxLength": 120},
        "summary": {"type": "string", "minLength": 12, "maxLength": 900},
        "priority": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
        "systems": {"type": "array", "items": {"type": "string"}},
        "requirements": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "statement", "kind"],
                "properties": {
                    "id": {"type": "string", "minLength": 1, "maxLength": 12},
                    "statement": {"type": "string", "minLength": 8, "maxLength": 280},
                    "kind": {
                        "type": "string",
                        "enum": ["functional", "non_functional", "constraint"],
                    },
                },
            },
        },
        "risks": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["statement", "severity"],
                "properties": {
                    "statement": {"type": "string", "minLength": 8, "maxLength": 280},
                    "severity": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
                },
            },
        },
        "open_questions": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"},
    },
}
