"""Shared LLM access layer: Claude (Anthropic API / `claude` CLI) or a local Ollama model.

The provider is chosen per task. Resolution order:
1. ``{TASK}_PROVIDER`` env var (EVAL_PROVIDER, FIELD_MATCH_PROVIDER, TAILOR_PROVIDER)
2. ``LLM_PROVIDER`` env var (global override)
3. the built-in default for the task

There is deliberately NO automatic fallback from local to Claude: a failed local
call returns None and the caller's retry/skip logic applies. Silent fallback
would hide token spend.

Never log prompts, responses, or resume content from this module.
"""
import logging
import os
import re
import subprocess
from dataclasses import dataclass
from typing import Any

import requests

logger = logging.getLogger(__name__)

CLAUDE = "claude"
LOCAL = "local"
_PROVIDERS = (CLAUDE, LOCAL)

# Whole-generation timeout for non-streaming Ollama requests. Generous because the
# first request after idle also pays the model load time.
_LOCAL_TIMEOUT_S = 180
# Ollama's default context (~4k) silently truncates resume + JD.
_LOCAL_NUM_CTX = 8192
_DEFAULT_OLLAMA_HOST = "http://localhost:11434"


@dataclass(frozen=True)
class TaskConfig:
    default_provider: str
    claude_model: str
    local_model_env: str
    local_model_default: str
    cli_timeout_s: int


TASKS: dict[str, TaskConfig] = {
    "eval": TaskConfig(LOCAL, "claude-sonnet-4-5", "LOCAL_MODEL_EVAL", "qwen3:8b", 120),
    "field_match": TaskConfig(
        LOCAL, "claude-haiku-4-5-20251001", "LOCAL_MODEL_FIELD_MATCH", "qwen3:8b", 60
    ),
    "tailor": TaskConfig(CLAUDE, "claude-sonnet-4-5", "LOCAL_MODEL_TAILOR", "qwen3:8b", 180),
}

# Drop reasoning: everything up to the LAST closing tag. Some thinking-only models emit
# a bare "</think>" with no opening tag, so we can't require a matched pair.
_THINK_RE = re.compile(r"^.*</think>", re.DOTALL)


def _config(task: str) -> TaskConfig:
    try:
        return TASKS[task]
    except KeyError:
        raise ValueError(f"Unknown LLM task '{task}'; expected one of {sorted(TASKS)}") from None


def _provider_for(task: str) -> str:
    cfg = _config(task)
    raw = (
        os.environ.get(f"{task.upper()}_PROVIDER")
        or os.environ.get("LLM_PROVIDER")
        or cfg.default_provider
    )
    provider = raw.strip().lower()
    if provider not in _PROVIDERS:
        raise ValueError(f"Invalid LLM provider '{raw}' for task '{task}'; use one of {_PROVIDERS}")
    return provider


def resolve(task: str) -> tuple[str, str]:
    """Return (provider, model) that call_llm() would use for this task right now.

    For the Claude provider without ANTHROPIC_API_KEY the `claude` CLI is used and
    the exact model is unknown, so it is reported as "claude-cli".
    """
    cfg = _config(task)
    provider = _provider_for(task)
    if provider == LOCAL:
        return LOCAL, os.environ.get(cfg.local_model_env) or cfg.local_model_default
    if os.environ.get("ANTHROPIC_API_KEY"):
        return CLAUDE, cfg.claude_model
    return CLAUDE, "claude-cli"


def call_llm(
    task: str,
    system: str,
    user_msg: str,
    max_tokens: int = 1024,
    json_schema: dict[str, Any] | None = None,
) -> str | None:
    """Send one prompt to the provider configured for `task`. Returns text, or None on failure.

    `json_schema` constrains decoding on the local provider; the Claude provider
    ignores it (callers still validate the output with Pydantic either way).
    """
    provider, model = resolve(task)
    if provider == LOCAL:
        return _call_local(task, model, system, user_msg, max_tokens, json_schema)
    return _call_claude(task, model, system, user_msg, max_tokens)


def _call_claude(task: str, model: str, system: str, user_msg: str, max_tokens: int) -> str | None:
    """Anthropic API if ANTHROPIC_API_KEY is set, otherwise the authenticated `claude` CLI."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        try:
            from anthropic import Anthropic

            client = Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
            response = client.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user_msg}],
            )
            return response.content[0].text.strip()
        except Exception as exc:
            logger.warning("Anthropic API call failed: %s", exc)
            return None

    full_prompt = f"{system}\n\n---\n\n{user_msg}"
    try:
        result = subprocess.run(
            ["claude", "-p", full_prompt],
            capture_output=True,
            text=True,
            timeout=_config(task).cli_timeout_s,
        )
        if result.returncode == 0:
            return result.stdout.strip()
        logger.warning("claude CLI non-zero exit: %s", result.stderr[:200])
    except FileNotFoundError:
        logger.error("No LLM available: set ANTHROPIC_API_KEY or install the claude CLI")
    except subprocess.TimeoutExpired:
        logger.error("claude CLI timed out")
    return None


def _call_local(
    task: str,
    model: str,
    system: str,
    user_msg: str,
    max_tokens: int,
    json_schema: dict[str, Any] | None,
) -> str | None:
    """One non-streaming chat request to a local Ollama server."""
    host = (os.environ.get("OLLAMA_HOST") or _DEFAULT_OLLAMA_HOST).rstrip("/")
    if not host.startswith(("http://", "https://")):
        host = f"http://{host}"  # OLLAMA_HOST is often set as a bare host:port

    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user_msg},
        ],
        # One complete response: every caller needs the full text before it can
        # parse/validate, so streaming would only add chunk-reassembly code.
        "stream": False,
        # Qwen3-style models otherwise emit long reasoning that bloats latency
        # and pollutes JSON output.
        "think": False,
        "options": {"num_ctx": _LOCAL_NUM_CTX, "num_predict": max_tokens, "temperature": 0},
    }
    if json_schema is not None:
        payload["format"] = json_schema

    try:
        response = requests.post(f"{host}/api/chat", json=payload, timeout=_LOCAL_TIMEOUT_S)
    except requests.ConnectionError:
        logger.error("Ollama not reachable at %s (task=%s). Start it with `ollama serve`.", host, task)
        return None
    except requests.Timeout:
        logger.error("Ollama timed out after %ds (task=%s, model=%s)", _LOCAL_TIMEOUT_S, task, model)
        return None
    except requests.RequestException as exc:
        logger.error("Ollama request failed (task=%s): %s", task, type(exc).__name__)
        return None

    if response.status_code == 404:
        logger.error("Ollama model '%s' not found. Run `ollama pull %s`.", model, model)
        return None
    if not response.ok:
        logger.error("Ollama returned HTTP %d (task=%s, model=%s)", response.status_code, task, model)
        return None

    try:
        content = response.json()["message"]["content"]
    except (ValueError, KeyError, TypeError):
        logger.error("Ollama returned an unexpected response shape (task=%s)", task)
        return None
    return _THINK_RE.sub("", content).strip()
