#!/usr/bin/env bash
# Instala o actualiza la API como servicio de systemd en Debian, en modo público.
set -euo pipefail

cd "$(dirname "$0")/.."
APP_DIR="$(pwd)"
SERVICE="llm-brief"
RUN_USER="$(id -un)"

if [[ "$RUN_USER" == "root" ]]; then
  echo "Ejecutá este script con tu usuario normal. Te va a pedir sudo cuando haga falta."
  exit 1
fi
if ! command -v sudo >/dev/null 2>&1; then
  echo "Falta sudo. Instalalo o creá el servicio a mano siguiendo deploy/README.md."
  exit 1
fi

if ! python3 -c 'import sys, ensurepip; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
  echo "Instalo Python y venv."
  sudo apt-get update
  sudo apt-get install -y python3 python3-venv
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || {
    echo "Se necesita Python 3.11 o superior (Debian 12 o más nuevo)."
    exit 1
  }
fi

if [[ ! -x .venv/bin/python ]]; then
  python3 -m venv .venv
fi
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -e .

# Crea .env o completa el existente, sin pisar una clave ya generada.
PORT="$(PORT="${PORT:-}" .venv/bin/python - <<'PY'
import os, secrets
from pathlib import Path

env = Path(".env")
lines = env.read_text(encoding="utf-8").splitlines() if env.exists() else []
current = {}
for line in lines:
    if "=" in line and not line.lstrip().startswith("#"):
        key, value = line.split("=", 1)
        current[key.strip()] = value.strip()

updates = {"PUBLIC_MODE": "true"}
defaults = {
    "OLLAMA_URL": "http://127.0.0.1:11434",
    "OLLAMA_FALLBACK_URL": "",
    "OLLAMA_TIMEOUT_SECONDS": "240",
    "MAX_ATTEMPTS": "3",
    "MAX_INPUT_CHARS": "8000",
    "RATE_LIMIT_PER_MINUTE": "5",
    "MAX_CONCURRENT_BRIEFS": "1",
    "REQUEST_DEADLINE_SECONDS": "110",
    "JOB_DEADLINE_SECONDS": "600",
}
for key, value in defaults.items():
    if key not in current:
        updates[key] = value
if len(current.get("API_KEY", "")) < 24:
    updates["API_KEY"] = secrets.token_urlsafe(32)
port = os.environ.get("PORT") or current.get("PORT") or "8080"
if not port.isdigit():
    raise SystemExit("PORT tiene que ser un número.")
updates["PORT"] = port

kept = []
pending = dict(updates)
for line in lines:
    key = line.split("=", 1)[0].strip()
    if key not in updates:
        kept.append(line)
    elif key in pending:
        kept.append(f"{key}={pending.pop(key)}")
kept += [f"{key}={value}" for key, value in pending.items()]
fd = os.open(env, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as handle:
    handle.write("\n".join(kept) + "\n")
os.chmod(env, 0o600)
print(port)
PY
)"

sudo tee "/etc/systemd/system/${SERVICE}.service" >/dev/null <<EOF
[Unit]
Description=LLM Structured Output API
After=network-online.target
Wants=network-online.target

[Service]
User=${RUN_USER}
WorkingDirectory=${APP_DIR}
Environment=PYTHONUNBUFFERED=1
ExecStart="${APP_DIR}/.venv/bin/python" -m uvicorn app.main:app --host 127.0.0.1 --port ${PORT} --workers 1 --no-proxy-headers --no-server-header
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=read-only

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable "$SERVICE" >/dev/null
sudo systemctl restart "$SERVICE"

for _ in $(seq 1 20); do
  if systemctl is-active --quiet "$SERVICE" && .venv/bin/python - "$PORT" <<'PY' 2>/dev/null
import json, sys, urllib.error, urllib.request
try:
    response = urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/health", timeout=10)
except urllib.error.HTTPError as exc:
    response = exc
body = json.load(response)
if not body.get("auth_required"):
    sys.exit(1)
if body.get("status") != "ok":
    print("Aviso: la API arrancó, pero el modelo no responde. Revisá ik_llama.cpp.")
PY
  then
    echo
    echo "La API está corriendo en http://127.0.0.1:${PORT}"
    echo "Para ver la clave de acceso:  grep '^API_KEY=' ${APP_DIR}/.env"
    echo "Para ver los logs:            sudo journalctl -u ${SERVICE} -f"
    exit 0
  fi
  sleep 1
done

echo "La API no arrancó. Revisá: sudo journalctl -u ${SERVICE} -n 50 --no-pager"
echo "Si el puerto ${PORT} está ocupado, reintentá con otro: PORT=8090 bash deploy/install.sh"
exit 1
