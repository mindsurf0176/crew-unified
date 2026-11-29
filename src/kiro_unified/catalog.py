"""Public transport catalog; model access remains account dependent."""

PROVIDERS = (
    {"route": "codex-login", "name": "Codex", "auth": "official CLI login", "model": "auto", "cli": "inference-only Codex build", "key_env": []},
    {"route": "claude-login", "name": "Claude", "auth": "official CLI login", "model": "auto", "cli": "claude", "key_env": []},
    {"route": "gemini-login", "name": "Gemini", "auth": "official CLI login", "model": "auto", "cli": "gemini", "key_env": []},
    {"route": "openai-api", "name": "OpenAI API", "auth": "existing API key", "model": "<model-id>", "cli": None, "key_env": ["OPENAI_API_KEY"]},
    {"route": "anthropic-api", "name": "Anthropic API", "auth": "existing API key", "model": "<model-id>", "cli": None, "key_env": ["ANTHROPIC_API_KEY"]},
    {"route": "gemini-api", "name": "Gemini API", "auth": "existing API key", "model": "<model-id>", "cli": None, "key_env": ["GEMINI_API_KEY", "GOOGLE_API_KEY"]},
)


def parse_route(value: str) -> tuple[str, str]:
    route, separator, model = value.partition("/")
    if route not in {item["route"] for item in PROVIDERS}:
        raise ValueError("Unknown provider route.")
    if separator and not model.strip():
        raise ValueError("Model identifier must not be empty.")
    if route.endswith("-api") and (not separator or model == "auto"):
        raise ValueError("API routes require route/model-id with an explicit model identifier.")
    return route, model if separator else "auto"
