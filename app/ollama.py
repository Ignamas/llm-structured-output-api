from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from app.config import Settings


class OllamaError(Exception):
    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class ModelTarget:
    url: str
    model: str
    host: str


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
        if model in available:
            return model
    return next((model for model in available if "cloud" not in model), None)


class OllamaClient:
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

    async def list_models(self, url: str) -> list[str]:
        http = await self._http()
        try:
            response = await http.get(f"{url}/api/tags", timeout=4)
        except httpx.HTTPError as exc:
            raise OllamaError(f"No se pudo consultar {url}: {exc}") from exc
        if response.status_code >= 400:
            raise OllamaError(f"{url} respondió HTTP {response.status_code}")
        payload = response.json()
        models = payload.get("models") or []
        return [str(item.get("name") or "") for item in models if item.get("name")]

    async def resolve(self) -> ModelTarget:
        preferred = [self.settings.ollama_model, self.settings.ollama_fallback_model]
        errors: list[str] = []
        for url, host in self._candidates():
            try:
                available = await self.list_models(url)
            except OllamaError as exc:
                errors.append(str(exc))
                continue
            model = pick_model(available, preferred)
            if model:
                return ModelTarget(url=url, model=model, host=host)
            errors.append(f"{url} no tiene un modelo usable")
        detail = "; ".join(errors) if errors else "no hay URL de Ollama configurada"
        raise OllamaError(f"No hay un Ollama disponible. {detail}")

    async def health(self) -> dict[str, Any]:
        hosts = []
        for url, host in self._candidates():
            try:
                models = await self.list_models(url)
                hosts.append({"host": host, "url": url, "reachable": True, "models": models})
            except OllamaError as exc:
                hosts.append({"host": host, "url": url, "reachable": False, "error": str(exc)})
        reachable = any(item["reachable"] for item in hosts)
        return {"reachable": reachable, "hosts": hosts}

    async def chat(
        self,
        target: ModelTarget,
        messages: list[dict[str, str]],
        schema: dict[str, Any],
    ) -> ModelReply:
        http = await self._http()
        payload = {
            "model": target.model,
            "stream": False,
            "format": schema,
            "options": {"temperature": 0, "num_predict": 900},
            "messages": messages,
        }
        try:
            response = await http.post(f"{target.url}/api/chat", json=payload)
        except httpx.TimeoutException as exc:
            raise OllamaError(f"Timeout contra {target.host}") from exc
        except httpx.HTTPError as exc:
            raise OllamaError(f"Fallo de red contra {target.host}: {exc}") from exc

        if response.status_code == 400 and "format" in response.text.lower():
            payload["format"] = "json"
            try:
                response = await http.post(f"{target.url}/api/chat", json=payload)
            except httpx.HTTPError as exc:
                raise OllamaError(f"Fallo de red contra {target.host}: {exc}") from exc

        if response.status_code >= 500:
            raise OllamaError(f"Ollama {target.host} respondió HTTP {response.status_code}")
        if response.status_code >= 400:
            raise OllamaError(
                f"Ollama {target.host} rechazó el pedido: HTTP {response.status_code}",
                retryable=response.status_code in {408, 429},
            )

        body = response.json()
        content = ((body.get("message") or {}).get("content")) or ""
        return ModelReply(
            content=content,
            model=str(body.get("model") or target.model),
            host=target.host,
            prompt_tokens=_optional_int(body.get("prompt_eval_count")),
            completion_tokens=_optional_int(body.get("eval_count")),
        )


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
