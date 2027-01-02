from __future__ import annotations

import asyncio
import json
import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.extractor import BriefExtractor, ExtractionFailed
from app.observability import Timer, configure_logging, log_event, metrics
from app.jobs import JobStore
from app.llm import LlmClient
from app.schemas import BRIEF_JSON_SCHEMA, BriefMeta, BriefRequest, BriefResponse
from app.security import MAX_BODY_BYTES, PublicGuard, client_id, is_public_path, public_model_name

configure_logging()
logger = logging.getLogger("api")

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
EXAMPLES = ROOT / "examples"


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.guard = PublicGuard(settings)
    client = LlmClient(settings)
    app.state.llm = client
    app.state.extractor = BriefExtractor(client, settings)
    app.state.jobs = JobStore()
    yield
    await app.state.jobs.shutdown()
    await client.aclose()


app = FastAPI(
    title="LLM Structured API",
    description="Convierte una nota técnica en un brief JSON validado.",
    version="0.1.0",
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


def _openapi() -> dict:
    if app.openapi_schema:
        return app.openapi_schema
    spec = get_openapi(title=app.title, version=app.version, description=app.description, routes=app.routes)
    if settings.public_mode:
        spec.setdefault("components", {})["securitySchemes"] = {
            "ApiKey": {"type": "apiKey", "in": "header", "name": "X-API-Key"}
        }
        spec["security"] = [{"ApiKey": []}]
    app.openapi_schema = spec
    return spec


app.openapi = _openapi


def _error(request: Request, status: int, code: str, message: str, retry_after: int = 0) -> JSONResponse:
    headers = {"Retry-After": str(retry_after)} if retry_after else None
    return JSONResponse(
        {"error": code, "message": message, "request_id": request.state.request_id},
        status_code=status,
        headers=headers,
    )


def _client(request: Request) -> str:
    peer = request.client.host if request.client else None
    return client_id(peer, request.headers.get("cf-connecting-ip"))


def _check_access(request: Request, guard: PublicGuard) -> JSONResponse | None:
    if is_public_path(request.url.path):
        return None
    client = _client(request)
    wait = guard.auth_failures.retry_after(client)
    if wait:
        return _error(request, 429, "too_many_auth_failures", "Demasiados intentos con una clave inválida.", wait)
    key = request.headers.get("x-api-key")
    if not guard.accepts(key):
        if key:
            guard.auth_failures.record(client)
        return _error(request, 401, "unauthorized", "Falta la clave de acceso o es incorrecta.")
    if request.method == "POST":
        length = request.headers.get("content-length", "")
        if not length.isdigit() or "transfer-encoding" in request.headers:
            return _error(request, 411, "length_required", "El pedido necesita Content-Length.")
        if int(length) > MAX_BODY_BYTES:
            return _error(request, 413, "body_too_large", "El pedido es demasiado grande.")
    return None


@app.middleware("http")
async def request_context(request: Request, call_next):
    guard: PublicGuard = request.app.state.guard
    supplied = None if guard.enabled else request.headers.get("x-request-id")
    request_id = supplied or uuid.uuid4().hex[:12]
    request.state.request_id = request_id
    timer = Timer()
    denied = _check_access(request, guard) if guard.enabled else None
    response = denied or await call_next(request)
    response.headers["x-request-id"] = request_id
    if guard.enabled:
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if not request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
    path = request.url.path
    polling = request.method == "GET" and path.startswith("/v1/jobs/") and response.status_code == 200
    if path.startswith("/v1/") and not polling:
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
async def index(request: Request) -> Response:
    page = STATIC / "index.html"
    if not request.app.state.guard.enabled:
        return FileResponse(page)
    # Muestra el formulario de acceso desde el primer render, sin esperar a /health.
    html = page.read_text(encoding="utf-8")
    html = html.replace('<form id="access" class="panel access" hidden>', '<form id="access" class="panel access">')
    html = html.replace('id="workspace">', 'id="workspace" hidden>')
    html = html.replace('id="observability"', 'id="observability" hidden')
    return HTMLResponse(html)


@app.get("/health")
async def health(request: Request) -> JSONResponse:
    guard: PublicGuard = request.app.state.guard
    if guard.enabled:
        report = await guard.health(request.app.state.llm.health)
        return JSONResponse(
            {"status": "ok" if report["reachable"] else "degraded", "auth_required": True, "model": report},
            status_code=200 if report["reachable"] else 503,
        )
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


def _admit(request: Request, text: str, guard: PublicGuard) -> JSONResponse | None:
    """Valida el largo y, en modo público, reserva un lugar para procesar."""
    if len(text) > settings.max_input_chars:
        return _error(request, 400, "input_too_long", "El texto supera el máximo permitido.")
    if not guard.enabled:
        return None
    client = _client(request)
    wait = guard.briefs.retry_after(client)
    if wait:
        return _error(request, 429, "rate_limited", f"Llegaste al límite de pedidos. Probá de nuevo en {wait} s.", wait)
    if guard.in_flight >= guard.max_concurrent:
        return _error(request, 429, "model_busy", "El modelo está atendiendo otro pedido. Probá de nuevo en unos segundos.", 15)
    guard.briefs.record(client)
    guard.in_flight += 1
    return None


def _release(guard: PublicGuard) -> None:
    if guard.enabled:
        guard.in_flight -= 1


@app.post("/v1/briefs", response_model=BriefResponse)
async def create_brief(payload: BriefRequest, request: Request) -> JSONResponse:
    guard: PublicGuard = request.app.state.guard
    rejected = _admit(request, payload.text, guard)
    if rejected:
        return rejected
    try:
        return await _run_brief(request.app, request.state.request_id, payload.text, guard, guard.deadline)
    finally:
        _release(guard)


@app.post("/v1/jobs", status_code=202)
async def create_job(payload: BriefRequest, request: Request) -> JSONResponse:
    """Igual que /v1/briefs, pero responde enseguida y el resultado se consulta después."""
    guard: PublicGuard = request.app.state.guard
    rejected = _admit(request, payload.text, guard)
    if rejected:
        return rejected
    application, request_id, text = request.app, request.state.request_id, payload.text

    async def work() -> tuple[int, dict]:
        response = await _run_brief(application, request_id, text, guard, guard.job_deadline)
        return response.status_code, json.loads(response.body)

    job = application.state.jobs.start(request_id, work, lambda: _release(guard))
    return JSONResponse(job.view(), status_code=202, headers={"Location": f"/v1/jobs/{job.id}"})


@app.get("/v1/jobs/{job_id}")
async def get_job(job_id: str, request: Request) -> JSONResponse:
    job = request.app.state.jobs.get(job_id)
    if job is None:
        return _error(request, 404, "job_not_found", "El pedido no existe o ya venció.")
    return JSONResponse(job.view())


async def _run_brief(
    application: FastAPI, request_id: str, text: str, guard: PublicGuard, deadline: float
) -> JSONResponse:
    timer = Timer()
    try:
        extraction = application.state.extractor.extract(text, request_id)
        if guard.enabled:
            try:
                extraction_result = await asyncio.wait_for(extraction, timeout=deadline)
            except asyncio.TimeoutError as exc:
                raise ExtractionFailed(
                    "El modelo tardó demasiado en responder. Probá con una nota más corta.",
                    code="deadline_exceeded",
                    attempts=[],
                    status_code=504,
                ) from exc
        else:
            extraction_result = await extraction
        brief, target, attempts, prompt_tokens, completion_tokens = extraction_result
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
                "input_chars": len(text),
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
        message = str(exc)
        failed = [item.model_dump() for item in exc.attempts]
        if guard.enabled:
            if exc.code == "model_unavailable":
                logger.warning("model_unavailable: %s", message)
                message = "No hay un servidor de modelo disponible."
            for item in failed:
                item["model"] = public_model_name(item["model"])
                if item["outcome"] == "transport_failed":
                    item["detail"] = "Falló la comunicación con el modelo."
        return JSONResponse(
            {
                "error": exc.code,
                "message": message,
                "request_id": request_id,
                "attempts": failed,
            },
            status_code=exc.status_code,
        )

    latency_ms = timer.ms()
    meta = BriefMeta(
        request_id=request_id,
        model=public_model_name(target.model) if guard.enabled else target.model,
        host=target.host,
        attempts=len(attempts),
        latency_ms=latency_ms,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        retried=len(attempts) > 1,
    )
    trace = {
        "request_id": request_id,
        "ok": True,
        "latency_ms": latency_ms,
        "attempts": meta.attempts,
        "model": meta.model,
        "host": meta.host,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "input_chars": len(text),
    }
    if not guard.enabled:
        # En modo público las trazas son compartidas: no se guarda contenido del brief.
        trace["title"] = brief.title
    metrics.record_request(
        ok=True,
        latency_ms=latency_ms,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        trace=trace,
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
