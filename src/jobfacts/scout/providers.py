"""Chat providers for the scout. All are called through the `openai` SDK's chat-completions
interface, so switching provider means setting another API key (or JOBFACTS_SCOUT_PROVIDER).

Keys are never printed: error messages name variables, not values.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass

from dotenv import load_dotenv
from openai import OpenAI

from jobfacts.extract import llm

PROVIDER_VAR = "JOBFACTS_SCOUT_PROVIDER"
MODEL_VAR = "JOBFACTS_SCOUT_MODEL"
BASE_URL_VAR = "JOBFACTS_SCOUT_BASE_URL"
API_KEY_VAR = "JOBFACTS_SCOUT_API_KEY"
CUSTOM = "custom"


@dataclass(frozen=True)
class Provider:
    name: str
    key_env: str
    base_url: str
    default_model: str
    params: dict  # extra keyword arguments for chat.completions.create


OPENROUTER_MODEL = "openai/gpt-6-luna"

# The order is the auto-detection order: the first provider whose key is set is used.
PROVIDERS = [
    # OpenRouter routes to many model families, including reasoning models (`openai/gpt-6-luna`,
    # `anthropic/claude-haiku-5.5`) that do not accept `temperature` (verified against OpenRouter's
    # model metadata on 2026-12-08). Send no extra parameters; the prompt asks for JSON.
    Provider(
        "openrouter",
        "OPENROUTER_API_KEY",
        "https://openrouter.ai/api/v1",
        OPENROUTER_MODEL,
        {},
    ),
    # Anthropic's OpenAI-compatibility endpoint answers HTTP 400 to
    # response_format={"type": "json_object"} and, on recent models, to any temperature below 1
    # (verified from Anthropic's docs on 2026-12-05). So send neither; the prompt asks for JSON
    # and `parse_json` accepts a fenced reply.
    Provider(
        "anthropic", "ANTHROPIC_API_KEY", "https://api.anthropic.com/v1/", "claude-haiku-5-5", {}
    ),
    Provider(
        "deepseek",
        "DEEPSEEK_API_KEY",
        "https://api.deepseek.com",
        llm.DEEPSEEK_MODEL,
        {
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "extra_body": {"thinking": {"type": "disabled"}},
        },
    ),
]


class ProviderError(ValueError):
    """No usable provider. The message names variables and never holds a key."""


def _set(env: Mapping[str, str], name: str) -> str:
    return (env.get(name) or "").strip()


def choose(env: Mapping[str, str] = os.environ) -> tuple[Provider, str]:
    """The provider and model to use: the named provider, else the first with a key set."""
    wanted = _set(env, PROVIDER_VAR).lower()
    override = _set(env, MODEL_VAR)
    if wanted == CUSTOM:
        missing = [v for v in (BASE_URL_VAR, API_KEY_VAR, MODEL_VAR) if not _set(env, v)]
        if missing:
            raise ProviderError(f"provider custom needs {', '.join(missing)}")
        return Provider(CUSTOM, API_KEY_VAR, _set(env, BASE_URL_VAR), override, {}), override
    if wanted:
        by_name = {p.name: p for p in PROVIDERS}
        if wanted not in by_name:
            allowed = [*by_name, CUSTOM]
            raise ProviderError(f"unknown {PROVIDER_VAR} {wanted!r}; allowed: {allowed}")
        provider = by_name[wanted]
        if not _set(env, provider.key_env):
            raise ProviderError(f"provider {wanted} needs {provider.key_env}")
        return provider, override or provider.default_model
    for provider in PROVIDERS:
        if _set(env, provider.key_env):
            return provider, override or provider.default_model
    names = ", ".join(p.key_env for p in PROVIDERS)
    raise ProviderError(f"no chat provider: set one of {names} (or {PROVIDER_VAR}=custom)")


def make_client(provider: Provider, env: Mapping[str, str] = os.environ):
    return OpenAI(
        api_key=_set(env, provider.key_env),
        base_url=provider.base_url,
        timeout=120,
        max_retries=2,
    )


def from_env() -> tuple[Provider, str, OpenAI]:
    load_dotenv()
    provider, model = choose()
    return provider, model, make_client(provider)
