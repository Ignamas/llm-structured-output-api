# LLM Structured Output API

FastAPI service that turns messy technical notes into validated JSON, with retries and request observability.

API en Python que convierte una nota técnica desordenada en un brief JSON validado. Si el modelo devuelve algo que no cumple el contrato, la API reintenta y deja cada intento medido.

Este es un proyecto personal de portfolio para roles de IA Engineering. No forma parte de un producto en producción.

## Qué problema resuelve

Un modelo puede escribir un párrafo convincente y, aun así, devolver un campo de más, una prioridad inventada o un JSON roto. Un sistema que consume esa salida no puede adivinar. Esta API trata al modelo como un componente falible:

1. Pide un objeto con schema fijo.
2. Valida la respuesta con Pydantic.
3. Si falla, reintenta con el error concreto.
4. Si sigue fallando, responde 502. Nunca entrega un JSON sin validar.
5. Registra latencia, tokens, reintentos y request id.

El dominio del demo es un brief técnico: título, resumen, prioridad, sistemas, requisitos, riesgos, preguntas abiertas y confianza.

## Arquitectura

```text
Consola web  →  POST /v1/briefs
                    │
                    ├─ valida la entrada
                    ├─ resuelve el modelo (ik_llama.cpp u Ollama)
                    ├─ llama al modelo con el schema
                    ├─ extrae JSON y valida TechnicalBrief
                    ├─ reintenta hasta MAX_ATTEMPTS
                    └─ registra métricas y logs JSON
```

La consola en `/` sirve para mostrar el flujo. El contrato vive en la API, no en la pantalla.

## Decisiones

- **El schema manda.** `priority` solo acepta `low`, `medium`, `high` o `critical`. Un campo extra hace fallar la validación.
- **Una normalización acotada.** Si el modelo devuelve `confidence` como porcentaje entre 1 y 100, la API la pasa a la escala 0-1 antes de validar. Cualquier otro desvío se rechaza.
- **El texto del usuario es dato.** El prompt pide ignorar instrucciones metidas dentro de la nota.
- **Reintento con causa.** El segundo intento recibe los errores de validación, no un “probá de nuevo” genérico.
- **Falla cerrada.** Tres respuestas inválidas terminan en error. El cliente no recibe un brief a medias.
- **Observabilidad mínima y útil.** `/metrics` expone pedidos, éxitos, fallos, reintentos, p50, p95 y tokens. `/v1/traces` muestra los últimos request id. Los logs salen en JSON por stdout.
- **Modelo local.** El demo habla con ik_llama.cpp por la API compatible con OpenAI. Si esa API no está, prueba Ollama. No hace falta una API key de un proveedor cloud.

## Requisitos

- Python 3.11 o superior
- Un servidor local de modelo: [ik_llama.cpp](https://github.com/ikawrakow/ik_llama.cpp) o [Ollama](https://ollama.com/)
- Docker, si preferís levantar solo la API en contenedor

## Cómo correrlo

```bash
python -m venv .venv
```

En Windows:

```bash
.venv\Scripts\activate
pip install -e ".[dev]"
copy .env.example .env
```

En Linux o macOS:

```bash
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

Editá `.env` con la URL del servidor de modelo. En ik_llama.cpp, `OLLAMA_MODEL` puede ser la ruta del GGUF; si no coincide, la API usa el modelo cargado. Después:

```bash
uvicorn app.main:app --reload --port 8080
```

Abrí [http://localhost:8080](http://localhost:8080).

Con Docker:

```bash
docker compose up --build
```

Si el servidor de modelo corre en la misma máquina, dentro del contenedor la URL suele ser `http://host.docker.internal:11434`.

## Publicarlo en internet

[deploy/README.md](deploy/README.md) explica cómo instalar la API como servicio en Debian y exponerla con Cloudflare Tunnel. El modo público agrega API key, límite de pedidos, control de concurrencia y procesamiento en segundo plano para respuestas largas.

## Endpoints

| Método | Ruta | Qué hace |
| --- | --- | --- |
| `GET` | `/health` | Indica si el servidor de modelo configurado responde |
| `GET` | `/metrics` | Contadores, latencia p50/p95 y tokens |
| `GET` | `/v1/traces` | Últimos pedidos, sin guardar el texto de origen |
| `GET` | `/v1/schema` | Schema que tiene que cumplir el brief |
| `POST` | `/v1/briefs` | Extrae y valida el brief |
| `POST` | `/v1/jobs` | Inicia la misma extracción en segundo plano |
| `GET` | `/v1/jobs/{job_id}` | Estado y resultado de ese trabajo |
| `GET` | `/docs` | OpenAPI |

Ejemplo:

```bash
curl -X POST http://localhost:8080/v1/briefs ^
  -H "Content-Type: application/json" ^
  -d "{\"text\":\"El listado de cobranzas tarda mas de 8 segundos cuando hay muchas facturas abiertas y necesitamos paginarlo de a 50.\"}"
```

Respuesta exitosa:

```json
{
  "data": {
    "title": "Listado de cobranzas lento",
    "summary": "La grilla tarda más de 8 segundos con muchas facturas abiertas.",
    "priority": "high",
    "systems": ["PostgreSQL"],
    "requirements": [
      {
        "id": "R1",
        "statement": "El listado tiene que paginar de a 50 facturas.",
        "kind": "functional"
      }
    ],
    "risks": [],
    "open_questions": ["¿El índice actual alcanza para el nuevo filtro?"],
    "confidence": 0.7
  },
  "meta": {
    "request_id": "a1b2c3d4e5f6",
    "model": "qwen2.5:7b",
    "host": "primario",
    "attempts": 1,
    "latency_ms": 1840,
    "prompt_tokens": 220,
    "completion_tokens": 180,
    "retried": false
  }
}
```

Si el modelo no cierra el contrato:

```json
{
  "error": "schema_validation_failed",
  "message": "El modelo no devolvió un brief válido después de los reintentos.",
  "request_id": "a1b2c3d4e5f6",
  "attempts": []
}
```

## Tests

```bash
pytest
```

Los tests no llaman al modelo. Cubren el parseo del JSON, la lectura de la respuesta compatible con OpenAI, la normalización de `confidence`, el reintento por schema inválido, el reintento por error de red el rechazo de una entrada corta y las protecciones del modo público.

## Qué mirar en una demo

1. Cargar el ejemplo de requerimiento y extraer el brief.
2. Mostrar que la respuesta trae `request_id`, intentos, latencia y tokens.
3. Abrir `/metrics` y `/v1/traces`.
4. Contar que un JSON inválido no se entrega: se reintenta o se rechaza.


## Límites conocidos

- Las métricas viven en memoria. Al reiniciar el proceso, vuelven a cero.
- La defensa contra inyección de prompt es una instrucción, no un clasificador aparte.
- La calidad del brief depende del modelo local. Un modelo chico puede necesitar el reintento más seguido.
- Por defecto no hay autenticación. Para exponerla en internet hay que activar `PUBLIC_MODE`, como explica [deploy/README.md](deploy/README.md).
- El modo público usa una sola clave compartida. No hay usuarios ni cuotas por persona.

## Siguiente paso del portfolio

Este repo cubre la capa de producción de un LLM: contrato, reintentos y medición. El siguiente proyecto natural es un RAG con informe de evaluación, y después un agente chico con herramientas y límites.
