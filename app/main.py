from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.extractor import BriefExtractor, ExtractionFailed
from app.observability import Timer, configure_logging, log_event, metrics
from app.llm import LlmClient
from app.schemas import BRIEF_JSON_SCHEMA, BriefMeta, BriefRequest, BriefResponse

configure_logging()
logger = logging.getLogger("api")

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
EXAMPLES = ROOT / "examples"


@asynccontextmanager
async def lifespan(app: FastAPI):
    client = LlmClient(settings)
    app.state.llm = client
    app.state.extractor = BriefExtractor(client, settings)
    yield
    await client.aclose()


app = FastAPI(
    title="LLM Structured API",
    description="Convierte una nota técnica en un brief JSON validado.",
    version="0.1.0",
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def request_context(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    request.state.request_id = request_id
    timer = Timer()
    response = await call_next(request)
    response.headers["x-request-id"] = request_id
    if request.url.path.startswith("/v1/"):
        log_event(
            logger,
            "http.request",
            request_id=request_id,
            method=request.method,
            path=request.url.path,
            status=response.status_code,
            latency_ms=timer.ms(),
        )
    return response


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/health")
async def health(request: Request) -> JSONResponse:
    report = await request.app.state.llm.health()
    status = 200 if report["reachable"] else 503
    return JSONResponse(
        {"status": "ok" if report["reachable"] else "degraded", "model": report, "ollama": report},
        status_code=status,
    )


@app.get("/metrics")
async def get_metrics() -> dict:
    return metrics.snapshot()


@app.get("/v1/traces")
async def traces() -> dict:
    return {"items": metrics.traces()}


@app.get("/v1/schema")
async def schema() -> dict:
    return BRIEF_JSON_SCHEMA


@app.get("/v1/examples/{name}")
async def example(name: str) -> JSONResponse:
    allowed = {"nota-requerimiento.txt", "nota-incidente.txt"}
    if name not in allowed:
        return JSONResponse({"error": "example_not_found"}, status_code=404)
    text = (EXAMPLES / name).read_text(encoding="utf-8")
    return JSONResponse({"name": name, "text": text})


@app.post("/v1/briefs", response_model=BriefResponse)
async def create_brief(payload: BriefRequest, request: Request) -> JSONResponse:
    request_id = request.state.request_id
    if len(payload.text) > settings.max_input_chars:
        return JSONResponse(
            {"error": "input_too_long", "message": "El texto supera el máximo permitido.", "request_id": request_id},
            status_code=400,
        )

    timer = Timer()
    try:
        brief, target, attempts, prompt_tokens, completion_tokens = await request.app.state.extractor.extract(
            payload.text,
            request_id,
        )
    except ExtractionFailed as exc:
        latency_ms = timer.ms()
        metrics.record_request(
            ok=False,
            latency_ms=latency_ms,
            prompt_tokens=sum(item.prompt_tokens or 0 for item in exc.attempts),
            completion_tokens=sum(item.completion_tokens or 0 for item in exc.attempts),
            trace={
                "request_id": request_id,
                "ok": False,
                "latency_ms": latency_ms,
                "attempts": len(exc.attempts),
                "error": exc.code,
                "input_chars": len(payload.text),
            },
        )
        log_event(
            logger,
            "brief.failed",
            request_id=request_id,
            error=exc.code,
            attempts=len(exc.attempts),
            latency_ms=latency_ms,
        )
        return JSONResponse(
            {
                "error": exc.code,
                "message": str(exc),
                "request_id": request_id,
                "attempts": [item.model_dump() for item in exc.attempts],
            },
            status_code=exc.status_code,
        )

    latency_ms = timer.ms()
    meta = BriefMeta(
        request_id=request_id,
        model=target.model,
        host=target.host,
        attempts=len(attempts),
        latency_ms=latency_ms,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        retried=len(attempts) > 1,
    )
    metrics.record_request(
        ok=True,
        latency_ms=latency_ms,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        trace={
            "request_id": request_id,
            "ok": True,
            "latency_ms": latency_ms,
            "attempts": meta.attempts,
            "model": meta.model,
            "host": meta.host,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "title": brief.title,
            "input_chars": len(payload.text),
        },
    )
    log_event(
        logger,
        "brief.completed",
        request_id=request_id,
        model=meta.model,
        host=meta.host,
        attempts=meta.attempts,
        latency_ms=latency_ms,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        confidence=brief.confidence,
    )
    body = BriefResponse(data=brief, meta=meta)
    return JSONResponse(body.model_dump())
