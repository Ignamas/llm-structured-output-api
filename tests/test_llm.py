from app.llm import openai_content, openai_models, pick_model


def test_pick_model_falls_back_to_loaded_gguf() -> None:
    available = ["/home/naky/models/Qwen3-30B-A3B-UD-IQ2_XXS.gguf"]
    assert pick_model(available, ["qwen2.5:7b", "llama3.2:latest"]) == available[0]


def test_openai_models_reads_llama_cpp_payload() -> None:
    payload = {
        "data": [{"id": "/home/naky/models/Qwen3-30B-A3B-UD-IQ2_XXS.gguf"}],
        "models": [{"name": "legacy-name"}],
    }
    assert openai_models(payload) == ["/home/naky/models/Qwen3-30B-A3B-UD-IQ2_XXS.gguf"]


def test_openai_content_reads_chat_completion() -> None:
    payload = {"choices": [{"message": {"role": "assistant", "content": '{"ok": true}'}}]}
    assert openai_content(payload) == '{"ok": true}'
