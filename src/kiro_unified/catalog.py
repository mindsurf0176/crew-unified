"""Public transport catalog; model access remains account dependent."""
import re

PROVIDERS = (
    {"route": "codex-login", "name": "Codex", "auth": "official CLI login", "model": "auto", "cli": "inference-only Codex build", "key_env": []},
    {"route": "claude-login", "name": "Claude", "auth": "official CLI login", "model": "auto", "cli": "claude", "key_env": []},
    {"route": "gemini-login", "name": "Gemini", "auth": "official CLI login", "model": "auto", "cli": "gemini", "key_env": []},
    {"route": "opencodex", "name": "OpenCodex", "auth": "local OpenCodex proxy", "model": "<model-id>", "cli": None, "key_env": [], "upstream_auth": "managed-by-opencodex"},
    {"route": "antigravity-oauth", "name": "Antigravity OAuth (experimental)", "auth": "separate Crew OAuth login", "model": "<gemini-model-id>", "cli": None, "key_env": [],
     "experimental": True, "consumer_subscription_supported": False, "consumer_policy_supported": False},
    {"route": "openai-api", "name": "OpenAI API", "auth": "existing API key", "model": "<model-id>", "cli": None, "key_env": ["OPENAI_API_KEY"]},
    {"route": "anthropic-api", "name": "Anthropic API", "auth": "existing API key", "model": "<model-id>", "cli": None, "key_env": ["ANTHROPIC_API_KEY"]},
    {"route": "gemini-api", "name": "Gemini API", "auth": "existing API key", "model": "<model-id>", "cli": None, "key_env": ["GEMINI_API_KEY", "GOOGLE_API_KEY"]},
)


def parse_route(value: str) -> tuple[str, str]:
    if not isinstance(value, str):
        raise ValueError("Choose a provider route and model identifier.")
    route, separator, model = value.partition("/")
    if route not in {item["route"] for item in PROVIDERS}:
        raise ValueError("Unknown provider route.")
    if separator and not model.strip():
        raise ValueError("Model identifier must not be empty.")
    if route.endswith("-api") and (not separator or model == "auto"):
        raise ValueError("API routes require route/model-id with an explicit model identifier.")
    if route == "opencodex":
        from .opencodex_config import model_id
        if not separator:
            raise ValueError("OpenCodex requires an explicit route/model-id.")
        model_id(model)
    if route == "antigravity-oauth" and (not separator or not re.fullmatch(r"gemini-[0-9][A-Za-z0-9._-]{0,127}", model)):
        raise ValueError("Antigravity OAuth requires an explicit Gemini model ID; auto and third-party models are not supported.")
    return route, model if separator else "auto"
