from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from pydantic import ValidationError

from app.config import Settings
from app.observability import Timer, log_event, metrics
from app.ollama import ChatClient, ModelTarget, OllamaError
from app.prompts import SYSTEM_PROMPT, build_repair_prompt, build_user_prompt
from app.schemas import BRIEF_JSON_SCHEMA, AttemptTrace, TechnicalBrief

logger = logging.getLogger("extractor")

_THINK = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)


class ExtractionFailed(Exception):
    def __init__(
        self,
        message: str,
        *,
        code: str,
        attempts: list[AttemptTrace],
        status_code: int,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.attempts = attempts
        self.status_code = status_code


def extract_json_object(text: str) -> dict[str, Any]:
    cleaned = _THINK.sub("", text).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?", "", cleaned).strip()
        cleaned = re.sub(r"```$", "", cleaned).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("el modelo no devolvió un objeto JSON")
    try:
        parsed = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON inválido: {exc.msg}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("la raíz del JSON tiene que ser un objeto")
    return parsed


def normalize_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Acepta confidence en porcentaje y la pasa a la escala 0-1 del contrato."""
    confidence = payload.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        return payload
    if 1 < float(confidence) <= 100:
        normalized = dict(payload)
        normalized["confidence"] = round(float(confidence) / 100, 4)
        return normalized
    return payload


def validation_errors(exc: ValidationError) -> list[str]:
    lines = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ()))
        lines.append(f"{location}: {error.get('msg')}")
    return lines or ["la respuesta no cumple el schema"]


def backoff_seconds(attempt: int) -> float:
    return min(2.0, 0.4 * (2 ** (attempt - 1)))


class BriefExtractor:
    def __init__(self, client: ChatClient, settings: Settings, sleeper=asyncio.sleep) -> None:
        self.client = client
        self.settings = settings
        self.sleeper = sleeper

    async def extract(self, text: str, request_id: str) -> tuple[TechnicalBrief, ModelTarget, list[AttemptTrace], int, int]:
        try:
            target = await self.client.resolve()
        except OllamaError as exc:
            raise ExtractionFailed(
                str(exc),
                code="model_unavailable",
                attempts=[],
                status_code=503,
            ) from exc

        attempts: list[AttemptTrace] = []
        prompt_tokens = 0
        completion_tokens = 0
        previous = ""
        errors: list[str] = []
        last_code = "extraction_failed"

        for attempt in range(1, self.settings.max_attempts + 1):
            if attempt > 1:
                await self.sleeper(backoff_seconds(attempt - 1))

            user_prompt = (
                build_repair_prompt(text, previous, errors)
                if errors
                else build_user_prompt(text)
            )
            messages = [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ]
            timer = Timer()
            try:
                reply = await self.client.chat(target, messages, BRIEF_JSON_SCHEMA)
            except OllamaError as exc:
                trace = AttemptTrace(
                    attempt=attempt,
                    model=target.model,
                    host=target.host,
                    latency_ms=timer.ms(),
                    outcome="transport_failed",
                    detail=str(exc),
                )
                attempts.append(trace)
                metrics.record_attempt(retried=attempt > 1, outcome=trace.outcome)
                log_event(
                    logger,
                    "brief.attempt",
                    request_id=request_id,
                    attempt=attempt,
                    model=target.model,
                    host=target.host,
                    latency_ms=trace.latency_ms,
                    outcome=trace.outcome,
                    detail=trace.detail,
                )
                last_code = "model_error"
                if not exc.retryable or attempt == self.settings.max_attempts:
                    break
                continue

            prompt_tokens += reply.prompt_tokens or 0
            completion_tokens += reply.completion_tokens or 0
            previous = reply.content
            try:
                brief = TechnicalBrief.model_validate(normalize_payload(extract_json_object(reply.content)))
            except (ValueError, ValidationError) as exc:
                errors = [str(exc)] if isinstance(exc, ValueError) else validation_errors(exc)
                trace = AttemptTrace(
                    attempt=attempt,
                    model=reply.model,
                    host=reply.host,
                    latency_ms=timer.ms(),
                    prompt_tokens=reply.prompt_tokens,
                    completion_tokens=reply.completion_tokens,
                    outcome="validation_failed",
                    detail="; ".join(errors[:4]),
                )
                attempts.append(trace)
                metrics.record_attempt(retried=attempt > 1, outcome=trace.outcome)
                log_event(
                    logger,
                    "brief.attempt",
                    request_id=request_id,
                    attempt=attempt,
                    model=reply.model,
                    host=reply.host,
                    latency_ms=trace.latency_ms,
                    prompt_tokens=reply.prompt_tokens,
                    completion_tokens=reply.completion_tokens,
                    outcome=trace.outcome,
                    detail=trace.detail,
                )
                last_code = "schema_validation_failed"
                continue

            trace = AttemptTrace(
                attempt=attempt,
                model=reply.model,
                host=reply.host,
                latency_ms=timer.ms(),
                prompt_tokens=reply.prompt_tokens,
                completion_tokens=reply.completion_tokens,
                outcome="accepted",
            )
            attempts.append(trace)
            metrics.record_attempt(retried=attempt > 1, outcome=trace.outcome)
            log_event(
                logger,
                "brief.attempt",
                request_id=request_id,
                attempt=attempt,
                model=reply.model,
                host=reply.host,
                latency_ms=trace.latency_ms,
                prompt_tokens=reply.prompt_tokens,
                completion_tokens=reply.completion_tokens,
                outcome=trace.outcome,
            )
            used = ModelTarget(url=target.url, model=reply.model, host=reply.host, backend=target.backend)
            return brief, used, attempts, prompt_tokens, completion_tokens

        raise ExtractionFailed(
            "El modelo no devolvió un brief válido después de los reintentos.",
            code=last_code,
            attempts=attempts,
            status_code=502,
        )
