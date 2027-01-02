from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    ollama_url: str = "http://127.0.0.1:11434"
    ollama_fallback_url: str = ""
    ollama_model: str = "qwen2.5:7b"
    ollama_fallback_model: str = "llama3.2:latest"
    ollama_timeout_seconds: float = 120
    max_attempts: int = 3
    max_input_chars: int = 8000
    port: int = 8080

    # Modo público: pensado para exponer la API detrás de un túnel.
    public_mode: bool = False
    api_key: SecretStr = SecretStr("")
    rate_limit_per_minute: int = Field(default=5, ge=1)
    max_concurrent_briefs: int = Field(default=1, ge=1)
    # Cloudflare corta la conexión a los 125 segundos.
    request_deadline_seconds: float = Field(default=110, gt=0)
    job_deadline_seconds: float = Field(default=600, gt=0)


settings = Settings()
