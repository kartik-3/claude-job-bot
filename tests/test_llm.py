"""Tests for llm.py provider routing. No live network or subprocess calls."""
from unittest.mock import MagicMock, patch

import pytest
import requests

import llm

_ENV_VARS = [
    "LLM_PROVIDER", "EVAL_PROVIDER", "FIELD_MATCH_PROVIDER", "TAILOR_PROVIDER",
    "ANTHROPIC_API_KEY", "OLLAMA_HOST",
    "LOCAL_MODEL_EVAL", "LOCAL_MODEL_FIELD_MATCH", "LOCAL_MODEL_TAILOR",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for var in _ENV_VARS:
        monkeypatch.delenv(var, raising=False)


def _ollama_response(content: str = "hello", status: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    resp.ok = status < 400
    resp.json.return_value = {"message": {"content": content}}
    return resp


class TestResolve:
    def test_task_defaults(self):
        assert llm.resolve("eval") == ("local", "qwen3:8b")
        assert llm.resolve("field_match") == ("local", "qwen3:8b")
        assert llm.resolve("tailor") == ("claude", "claude-cli")

    def test_claude_with_api_key_reports_model(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
        assert llm.resolve("tailor") == ("claude", "claude-sonnet-4-5")
        monkeypatch.setenv("EVAL_PROVIDER", "claude")
        assert llm.resolve("eval") == ("claude", "claude-sonnet-4-5")
        monkeypatch.setenv("FIELD_MATCH_PROVIDER", "claude")
        assert llm.resolve("field_match") == ("claude", "claude-haiku-4-5-20251001")

    def test_global_override(self, monkeypatch):
        monkeypatch.setenv("LLM_PROVIDER", "claude")
        assert llm.resolve("eval")[0] == "claude"
        assert llm.resolve("field_match")[0] == "claude"

    def test_task_override_beats_global(self, monkeypatch):
        monkeypatch.setenv("LLM_PROVIDER", "claude")
        monkeypatch.setenv("EVAL_PROVIDER", "local")
        assert llm.resolve("eval")[0] == "local"
        assert llm.resolve("tailor")[0] == "claude"

    def test_local_model_env_override(self, monkeypatch):
        monkeypatch.setenv("LOCAL_MODEL_EVAL", "llama3.1:8b")
        assert llm.resolve("eval") == ("local", "llama3.1:8b")

    def test_invalid_provider_raises(self, monkeypatch):
        monkeypatch.setenv("EVAL_PROVIDER", "openai")
        with pytest.raises(ValueError):
            llm.resolve("eval")

    def test_unknown_task_raises(self):
        with pytest.raises(ValueError):
            llm.resolve("nope")


class TestLocalProvider:
    def test_payload(self):
        schema = {"type": "object"}
        with patch("llm.requests.post", return_value=_ollama_response("ok")) as post:
            out = llm.call_llm("eval", "sys", "user", max_tokens=500, json_schema=schema)
        assert out == "ok"
        url = post.call_args.args[0]
        payload = post.call_args.kwargs["json"]
        assert url == "http://localhost:11434/api/chat"
        assert payload["model"] == "qwen3:8b"
        assert payload["stream"] is False
        assert payload["think"] is False
        assert payload["format"] == schema
        assert payload["options"]["num_ctx"] == 8192
        assert payload["options"]["num_predict"] == 500
        assert payload["options"]["temperature"] == 0
        assert payload["messages"][0] == {"role": "system", "content": "sys"}
        assert payload["messages"][1] == {"role": "user", "content": "user"}

    def test_no_format_without_schema(self):
        with patch("llm.requests.post", return_value=_ollama_response()) as post:
            llm.call_llm("field_match", "s", "u", max_tokens=32)
        assert "format" not in post.call_args.kwargs["json"]

    def test_bare_host_gets_scheme(self, monkeypatch):
        monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:11500")
        with patch("llm.requests.post", return_value=_ollama_response()) as post:
            llm.call_llm("eval", "s", "u")
        assert post.call_args.args[0] == "http://127.0.0.1:11500/api/chat"

    def test_strips_think_blocks(self):
        with patch("llm.requests.post", return_value=_ollama_response("<think>hmm</think>\n{\"a\": 1}")):
            assert llm.call_llm("eval", "s", "u") == '{"a": 1}'

    def test_strips_bare_closing_think_tag(self):
        raw = "Okay, the user wants ok.\n</think>\n\nok"
        with patch("llm.requests.post", return_value=_ollama_response(raw)):
            assert llm.call_llm("field_match", "s", "u") == "ok"

    def test_connection_error_returns_none_without_claude(self):
        with patch("llm.requests.post", side_effect=requests.ConnectionError), \
             patch("llm._call_claude") as claude:
            assert llm.call_llm("eval", "s", "u") is None
        claude.assert_not_called()

    def test_timeout_returns_none(self):
        with patch("llm.requests.post", side_effect=requests.Timeout):
            assert llm.call_llm("eval", "s", "u") is None

    def test_missing_model_returns_none(self):
        with patch("llm.requests.post", return_value=_ollama_response(status=404)):
            assert llm.call_llm("eval", "s", "u") is None

    def test_bad_response_shape_returns_none(self):
        resp = _ollama_response()
        resp.json.return_value = {"unexpected": True}
        with patch("llm.requests.post", return_value=resp):
            assert llm.call_llm("eval", "s", "u") is None


class TestClaudeProvider:
    def test_tailor_does_not_touch_ollama(self, monkeypatch):
        monkeypatch.setattr(llm, "_call_claude", lambda *a, **k: "from claude")
        with patch("llm.requests.post") as post:
            assert llm.call_llm("tailor", "s", "u") == "from claude"
        post.assert_not_called()

    def test_api_path_uses_task_model(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
        monkeypatch.setenv("TAILOR_PROVIDER", "claude")
        client = MagicMock()
        client.messages.create.return_value.content = [MagicMock(text="  hi  ")]
        with patch("anthropic.Anthropic", return_value=client):
            assert llm.call_llm("tailor", "s", "u", max_tokens=99) == "hi"
        kwargs = client.messages.create.call_args.kwargs
        assert kwargs["model"] == "claude-sonnet-4-5"
        assert kwargs["max_tokens"] == 99

    def test_cli_fallback_without_key(self):
        done = MagicMock(returncode=0, stdout=" out \n", stderr="")
        with patch("llm.subprocess.run", return_value=done) as run:
            assert llm.call_llm("tailor", "s", "u") == "out"
        assert run.call_args.args[0][:2] == ["claude", "-p"]
