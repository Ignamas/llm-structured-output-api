#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [[ -x ".venv/Scripts/python.exe" ]]; then
  PYTHON=".venv/Scripts/python.exe"
elif [[ -x ".venv/bin/python" ]]; then
  PYTHON=".venv/bin/python"
else
  echo "No encontré el entorno virtual. Lo creo ahora."
  if command -v python >/dev/null 2>&1; then
    python -m venv .venv
  elif command -v python3 >/dev/null 2>&1; then
    python3 -m venv .venv
  else
    echo "Instalá Python 3.11 o superior y volvé a ejecutar este script."
    exit 1
  fi

  if [[ -x ".venv/Scripts/python.exe" ]]; then
    PYTHON=".venv/Scripts/python.exe"
  else
    PYTHON=".venv/bin/python"
  fi
fi

if [[ ! -f ".env" ]]; then
  cp .env.example .env
  echo "Creé .env desde .env.example. Revisá OLLAMA_URL antes de extraer un brief."
fi

if ! "$PYTHON" -c "import uvicorn, fastapi" >/dev/null 2>&1; then
  echo "Instalo las dependencias."
  "$PYTHON" -m pip install -e ".[dev]"
fi

HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8080}"

echo "Levantando LLM Structured Output API en http://${HOST}:${PORT}"
echo "Dejá esta ventana abierta. Para cortar el servidor: Ctrl+C"
exec "$PYTHON" -m uvicorn app.main:app --host "$HOST" --port "$PORT"
