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


settings = Settings()
