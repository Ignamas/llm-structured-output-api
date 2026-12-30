from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from app.config import Settings


class ModelError(Exception):
    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


# Compatibilidad con el nombre anterior del error.
OllamaError = ModelError


@dataclass(frozen=True)
class ModelTarget:
    url: str
    model: str
    host: str
    backend: str = "openai"


@dataclass(frozen=True)
class ModelReply:
    content: str
    model: str
    host: str
    prompt_tokens: int | None
    completion_tokens: int | None


class ChatClient(Protocol):
    async def resolve(self) -> ModelTarget: ...

    async def chat(
        self,
        target: ModelTarget,
        messages: list[dict[str, str]],
        schema: dict[str, Any],
    ) -> ModelReply: ...

    async def health(self) -> dict[str, Any]: ...


def pick_model(available: list[str], preferred: list[str]) -> str | None:
    for model in preferred:
        if model and model in available:
            return model
    return next((model for model in available if model and "cloud" not in model), None)


def openai_models(payload: dict[str, Any]) -> list[str]:
    rows = payload.get("data") or payload.get("models") or []
    names: list[str] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        name = item.get("id") or item.get("name") or item.get("model")
        if name:
            names.append(str(name))
    return names


def ollama_models(payload: dict[str, Any]) -> list[str]:
    rows = payload.get("models") or []
    return [str(item.get("name") or "") for item in rows if isinstance(item, dict) and item.get("name")]


def openai_content(payload: dict[str, Any]) -> str:
    choices = payload.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        return ""
    message = choices[0].get("message") or {}
    content = message.get("content") or ""
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and part.get("type") in {None, "text"}:
                parts.append(str(part.get("text") or ""))
            elif isinstance(part, str):
                parts.append(part)
        return "".join(parts)
    return str(content)


class LlmClient:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._client = client
        self._owns_client = client is None

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.settings.ollama_timeout_seconds)
        return self._client

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    def _candidates(self) -> list[tuple[str, str]]:
        urls = [(self.settings.ollama_url.rstrip("/"), "primario")]
        fallback = self.settings.ollama_fallback_url.strip().rstrip("/")
        if fallback and fallback != urls[0][0]:
            urls.append((fallback, "respaldo"))
        return urls

    async def _get_json(self, url: str) -> tuple[int, dict[str, Any] | None]:
        http = await self._http()
        try:
            response = await http.get(url, timeout=4)
        except httpx.HTTPError as exc:
            raise ModelError(f"No se pudo consultar {url}: {exc}") from exc
        if response.status_code == 404:
            return 404, None
        if response.status_code >= 400:
            raise ModelError(f"{url} respondió HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise ModelError(f"{url} no devolvió JSON") from exc
        if not isinstance(payload, dict):
            raise ModelError(f"{url} no devolvió un objeto JSON")
        return response.status_code, payload

    async def inspect(self, url: str) -> tuple[str, list[str]]:
        errors: list[str] = []
        try:
            status, payload = await self._get_json(f"{url}/v1/models")
            if status == 200 and payload is not None:
                models = openai_models(payload)
                if models:
                    return "openai", models
                errors.append(f"{url} no informó modelos en /v1/models")
        except ModelError as exc:
            errors.append(str(exc))

        try:
            status, payload = await self._get_json(f"{url}/api/tags")
            if status == 200 and payload is not None:
                models = ollama_models(payload)
                if models:
                    return "ollama", models
                errors.append(f"{url} no informó modelos en /api/tags")
        except ModelError as exc:
            errors.append(str(exc))

        detail = "; ".join(errors) if errors else f"{url} no respondió"
        raise ModelError(detail)

    async def resolve(self) -> ModelTarget:
        preferred = [self.settings.ollama_model, self.settings.ollama_fallback_model]
        errors: list[str] = []
        for url, host in self._candidates():
            try:
                backend, available = await self.inspect(url)
            except ModelError as exc:
                errors.append(str(exc))
                continue
            model = pick_model(available, preferred)
            if model:
                return ModelTarget(url=url, model=model, host=host, backend=backend)
            errors.append(f"{url} no tiene un modelo usable")
        detail = "; ".join(errors) if errors else "no hay URL de modelo configurada"
        raise ModelError(f"No hay un servidor de modelo disponible. {detail}")

    async def health(self) -> dict[str, Any]:
        hosts = []
        for url, host in self._candidates():
            try:
                backend, models = await self.inspect(url)
                hosts.append(
                    {
                        "host": host,
                        "url": url,
                        "reachable": True,
                        "backend": backend,
                        "models": models,
                    }
                )
            except ModelError as exc:
                hosts.append({"host": host, "url": url, "reachable": False, "error": str(exc)})
        reachable = any(item["reachable"] for item in hosts)
        return {"reachable": reachable, "hosts": hosts}

    async def chat(
        self,
        target: ModelTarget,
        messages: list[dict[str, str]],
        schema: dict[str, Any],
    ) -> ModelReply:
        if target.backend == "openai":
            return await self._chat_openai(target, messages, schema)
        return await self._chat_ollama(target, messages, schema)

    async def _chat_openai(
        self,
        target: ModelTarget,
        messages: list[dict[str, str]],
        schema: dict[str, Any],
    ) -> ModelReply:
        payload = {
            "model": target.model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": 900,
            "stream": False,
            "chat_template_kwargs": {"enable_thinking": False},
            "reasoning_effort": "none",
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "technical_brief", "schema": schema},
            },
        }
        response = await self._post(target, "/v1/chat/completions", payload)
        if response.status_code >= 400:
            payload["response_format"] = {"type": "json_object"}
            response = await self._post(target, "/v1/chat/completions", payload)
        body = self._read_body(target, response)
        usage = body.get("usage") or {}
        return ModelReply(
            content=openai_content(body),
            model=str(body.get("model") or target.model),
            host=target.host,
            prompt_tokens=_optional_int(usage.get("prompt_tokens")),
            completion_tokens=_optional_int(usage.get("completion_tokens")),
        )

    async def _chat_ollama(
        self,
        target: ModelTarget,
        messages: list[dict[str, str]],
        schema: dict[str, Any],
    ) -> ModelReply:
        payload = {
            "model": target.model,
            "stream": False,
            "format": schema,
            "options": {"temperature": 0, "num_predict": 900},
            "messages": messages,
        }
        response = await self._post(target, "/api/chat", payload)
        if response.status_code == 400 and "format" in response.text.lower():
            payload["format"] = "json"
            response = await self._post(target, "/api/chat", payload)
        body = self._read_body(target, response)
        content = ((body.get("message") or {}).get("content")) or ""
        return ModelReply(
            content=content,
            model=str(body.get("model") or target.model),
            host=target.host,
            prompt_tokens=_optional_int(body.get("prompt_eval_count")),
            completion_tokens=_optional_int(body.get("eval_count")),
        )

    async def _post(self, target: ModelTarget, path: str, payload: dict[str, Any]) -> httpx.Response:
        http = await self._http()
        try:
            return await http.post(f"{target.url}{path}", json=payload)
        except httpx.TimeoutException as exc:
            raise ModelError(f"Timeout contra {target.host}") from exc
        except httpx.HTTPError as exc:
            raise ModelError(f"Fallo de red contra {target.host}: {exc}") from exc

    def _read_body(self, target: ModelTarget, response: httpx.Response) -> dict[str, Any]:
        if response.status_code >= 500:
            raise ModelError(f"El servidor {target.host} respondió HTTP {response.status_code}")
        if response.status_code >= 400:
            raise ModelError(
                f"El servidor {target.host} rechazó el pedido: HTTP {response.status_code}",
                retryable=response.status_code in {408, 429},
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise ModelError(f"El servidor {target.host} no devolvió JSON") from exc
        if not isinstance(body, dict):
            raise ModelError(f"El servidor {target.host} no devolvió un objeto JSON")
        return body


# Compatibilidad con el cliente anterior.
OllamaClient = LlmClient


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
