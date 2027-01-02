# Publicar la API desde Debian

La API corre en el mismo servidor que el modelo y sale a internet por Cloudflare Tunnel. No hace falta abrir puertos en el router.

```text
Internet → Cloudflare Tunnel → API 127.0.0.1:8080 → ik_llama.cpp 127.0.0.1:11434
```

Publicá únicamente el puerto de la API. El puerto del modelo (11434) tiene que quedar privado.

## Qué cambia en modo público

Con `PUBLIC_MODE=true`:

- `/metrics` y todas las rutas `/v1/*` exigen el header `X-API-Key`. La consola web pide la clave al entrar.
- La API no arranca si `API_KEY` tiene menos de 24 caracteres.
- Cada IP puede pedir hasta `RATE_LIMIT_PER_MINUTE` briefs por minuto (5 por defecto).
- Se procesa un brief por vez (`MAX_CONCURRENT_BRIEFS=1`). Los demás reciben 429.
- `POST /v1/briefs` tiene un tope total de `REQUEST_DEADLINE_SECONDS` (110 s), por debajo de los 125 s que espera Cloudflare.
- La consola web usa `POST /v1/jobs`, que procesa en segundo plano y admite hasta `JOB_DEADLINE_SECONDS` (600 s).
- `/health` solo informa si el modelo responde. Las respuestas omiten la URL interna y la ruta del modelo, y las trazas no guardan el título del brief.

## 1. Instalar la API

Necesitás Debian 12 o superior, un usuario con `sudo` y el modelo corriendo en el puerto 11434.

```bash
sudo apt-get install -y git curl
git clone https://github.com/Ignamas/llm-structured-output-api.git
cd llm-structured-output-api
bash deploy/install.sh
```

El script crea el entorno virtual, genera `.env` con una clave aleatoria e instala el servicio `llm-brief`, que arranca solo al encender el servidor. Si el puerto 8080 está ocupado, usá `PORT=8090 bash deploy/install.sh`.

Para ver la clave:

```bash
grep '^API_KEY=' .env
```

## 2. Instalar cloudflared

```bash
sudo mkdir -p --mode=0755 /usr/share/keyrings
curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg | sudo tee /usr/share/keyrings/cloudflare-main.gpg >/dev/null
echo 'deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main' | sudo tee /etc/apt/sources.list.d/cloudflared.list
sudo apt-get update && sudo apt-get install -y cloudflared
```

## 3a. Prueba rápida, sin dominio

```bash
cloudflared tunnel --url http://127.0.0.1:8080
```

Abrí la URL `https://….trycloudflare.com` que aparece en la terminal. Cambia en cada ejecución y deja de funcionar al cortar el comando.

Para pedir además un código por email, agregá `--allowed-mail tu@email.com`. Con esa opción solo se puede entrar desde un navegador.

## 3b. Dirección fija, con dominio en Cloudflare

1. En el panel de Cloudflare, entrá a **Networking > Tunnels** y elegí **Create Tunnel**.
2. Elegí Debian y ejecutá en el servidor los comandos que muestra el panel.
3. En el túnel, abrí **Routes > Add route > Published application**.
4. Elegí un subdominio y poné `http://127.0.0.1:8080` en **Service URL**.

Como capa extra podés proteger ese subdominio con [Cloudflare Access](https://developers.cloudflare.com/cloudflare-one/access-controls/).

## Probar con curl

```bash
curl -X POST https://TU-DOMINIO/v1/jobs \
  -H "X-API-Key: TU_CLAVE" \
  -H "Content-Type: application/json" \
  -d '{"text":"El listado de cobranzas tarda mas de 8 segundos y necesitamos paginarlo de a 50."}'

# Consultá el resultado con el job_id devuelto, hasta que status sea "done".
curl https://TU-DOMINIO/v1/jobs/JOB_ID -H "X-API-Key: TU_CLAVE"
```

El resultado queda disponible 15 minutos. Si el modelo responde en menos de 110 s, también podés usar `POST /v1/briefs` con el mismo cuerpo.

## Mantenimiento

```bash
# Actualizar
git pull && bash deploy/install.sh

# Aplicar cambios en .env
sudo systemctl restart llm-brief

# Ver logs
sudo journalctl -u llm-brief -f

# Cambiar la clave: borrá la línea API_KEY y regenerala
sed -i '/^API_KEY=/d' .env && bash deploy/install.sh

# Apagar la API
sudo systemctl disable --now llm-brief
```

Los límites y las métricas viven en memoria, por eso el servicio usa un solo worker.
