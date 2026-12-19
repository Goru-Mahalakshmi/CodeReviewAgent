"""Tests for GroqClient retry, exponential backoff, 3-tier model fallback, and JSON repair."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from groq import BadRequestError, NotFoundError, RateLimitError

from agent.config import MAX_COMPLETION_TOKENS_CAP, Settings
from agent.groq_client import (
    GroqClient,
    GroqReviewError,
    parse_review_payload,
    repair_json_text,
)


def _make_settings(
    tmp_path: Path,
    *,
    groq_model: str = "openai/gpt-oss-120b",
    groq_fallback_model: str = "qwen/qwen3.8-27b",
    groq_last_resort_model: str = "openai/gpt-oss-20b",
    groq_max_tokens: int = 8192,
) -> Settings:
    return Settings(
        groq_api_key="test-key",
        groq_model=groq_model,
        groq_fallback_model=groq_fallback_model,
        groq_last_resort_model=groq_last_resort_model,
        groq_max_tokens=groq_max_tokens,
        hindsight_api_key="",
        hindsight_base_url="https://api.hindsight.vectorize.io",
        hindsight_bank_id="test-bank",
        hindsight_bank_mode="demo",
        band_agent_id="",
        band_api_key="",
        band_rest_url="https://app.band.ai",
        band_ws_url="wss://app.band.ai/api/v1/socket/websocket",
        review_cache_dir=tmp_path / "cache",
        max_diff_chars=28000,
        max_retries=3,
        base_backoff_seconds=0.5,
        rejection_suppress_threshold=2,
        recurring_escalate_threshold=3,
        log_level="INFO",
    )


def _make_completion(content: str) -> SimpleNamespace:
    msg = SimpleNamespace(content=content, tool_calls=None)
    choice = SimpleNamespace(message=msg)
    return SimpleNamespace(choices=[choice])


def _make_rate_limit_error() -> RateLimitError:
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    resp = httpx.Response(status_code=429, request=req)
    return RateLimitError("rate limited", response=resp, body={"error": {"message": "429"}})


def _make_not_found_error(model: str) -> NotFoundError:
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    resp = httpx.Response(status_code=404, request=req)
    return NotFoundError(
        f"model {model} does not exist",
        response=resp,
        body={"error": {"message": f"model {model} does not exist"}},
    )


def _make_bad_request(message: str, failed_generation: str | None = None) -> BadRequestError:
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    resp = httpx.Response(status_code=400, request=req)
    err_obj: dict[str, str] = {"message": message}
    if failed_generation is not None:
        err_obj["failed_generation"] = failed_generation
    return BadRequestError(message, response=resp, body={"error": err_obj})


def test_repair_json_handles_think_tags_fences_and_trailing_commas() -> None:
    raw = """<think>Let me inspect the diff carefully.</think>
```json
{
  "summary": "Looks mostly good, one null check missing.",
  "comments": [
    {
      "file": "orders.py",
      "line": 12,
      "severity": "high",
      "category": "bug",
      "comment": "Missing null check on customer_id",
      "suggested_fix": "Guard customer_id before lookup",
      "memory_basis": "",
    },
  ],
}
```"""
    repaired = repair_json_text(raw)
    parsed = json.loads(repaired)
    assert parsed["comments"][0]["file"] == "orders.py"

    review = parse_review_payload(raw, model_used="qwen/qwen3.8-27b", memory_enabled=False)
    assert review.comments[0].severity == "high"
    assert review.comments[0].memory_basis == ""


def test_repair_json_closes_truncated_output() -> None:
    truncated = '{"summary": "Partial review", "comments": [{"file": "a.py", "line": 4, "severity": "medium", "category": "bug", "comment": "Unchecked None", "suggested_fix": "Add check", "memory_basis": ""}'
    review = parse_review_payload(truncated, model_used="openai/gpt-oss-120b", memory_enabled=False)
    assert review.summary == "Partial review"
    assert len(review.comments) == 1


def test_retry_with_exponential_backoff_then_succeed(tmp_path: Path) -> None:
    sleeps: list[float] = []
    calls: list[dict] = []
    valid_json = json.dumps({"summary": "Clean PR", "comments": []})

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            assert kwargs["max_tokens"] <= MAX_COMPLETION_TOKENS_CAP
            if len(calls) < 3:
                raise _make_rate_limit_error()
            return _make_completion(valid_json)

    fake_sdk = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    client = GroqClient(
        _make_settings(tmp_path, groq_max_tokens=32000),
        client=fake_sdk,
        sleep_fn=sleeps.append,
    )

    result = client.generate_review("sys", "usr", use_memory=False)
    assert result.model_used == "openai/gpt-oss-120b"
    assert len(calls) == 3
    assert len(sleeps) == 2
    assert sleeps[0] >= 0.5
    assert sleeps[1] >= 1.0


def test_fallback_to_qwen_when_primary_exhausted(tmp_path: Path) -> None:
    sleeps: list[float] = []
    models_called: list[str] = []
    qwen_payload = "<think>reasoning</think>" + json.dumps(
        {
            "summary": "Fallback model caught issue.",
            "comments": [
                {
                    "file": "pay.py",
                    "line": 9,
                    "severity": "high",
                    "category": "error_handling",
                    "comment": "Swallowed exception",
                    "suggested_fix": "Log and re-raise PaymentError",
                    "memory_basis": "ignored when memory off",
                }
            ],
        }
    )

    class FakeCompletions:
        def create(self, **kwargs):
            models_called.append(kwargs["model"])
            assert kwargs["max_tokens"] <= MAX_COMPLETION_TOKENS_CAP
            if kwargs["model"] == "openai/gpt-oss-120b":
                raise _make_rate_limit_error()
            assert kwargs["response_format"] == {"type": "json_object"}
            return _make_completion(qwen_payload)

    fake_sdk = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    client = GroqClient(_make_settings(tmp_path), client=fake_sdk, sleep_fn=sleeps.append)

    result = client.generate_review("sys", "usr", use_memory=False)
    assert models_called == [
        "openai/gpt-oss-120b",
        "openai/gpt-oss-120b",
        "openai/gpt-oss-120b",
        "qwen/qwen3.8-27b",
    ]
    assert result.model_used == "qwen/qwen3.8-27b"
    assert result.comments[0].memory_basis == ""


def test_last_resort_model_kicks_in_when_primary_and_fallback_fail(tmp_path: Path) -> None:
    models_called: list[str] = []
    valid_json = json.dumps({"summary": "Last resort succeeded.", "comments": []})

    class FakeCompletions:
        def create(self, **kwargs):
            models_called.append(kwargs["model"])
            if kwargs["model"] in {"openai/gpt-oss-120b", "qwen/qwen3.8-27b"}:
                raise _make_not_found_error(kwargs["model"])
            return _make_completion(valid_json)

    fake_sdk = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    client = GroqClient(_make_settings(tmp_path), client=fake_sdk, sleep_fn=lambda _: None)

    result = client.generate_review("sys", "usr", use_memory=False)
    assert models_called == [
        "openai/gpt-oss-120b",
        "qwen/qwen3.8-27b",
        "openai/gpt-oss-20b",
    ]
    assert result.model_used == "openai/gpt-oss-20b"
    assert result.summary == "Last resort succeeded."


def test_bad_request_failed_generation_is_repaired(tmp_path: Path) -> None:
    failed_json = '{"summary": "Repaired from failed_generation", "comments": [],}'

    class FakeCompletions:
        def create(self, **kwargs):
            raise _make_bad_request("json_validate_failed", failed_generation=failed_json)

    fake_sdk = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    client = GroqClient(_make_settings(tmp_path), client=fake_sdk, sleep_fn=lambda _: None)

    result = client.generate_review("sys", "usr", use_memory=False)
    assert result.summary == "Repaired from failed_generation"


def test_all_models_fail_raises_groq_review_error(tmp_path: Path) -> None:
    class FakeCompletions:
        def create(self, **kwargs):
            raise _make_rate_limit_error()

    fake_sdk = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    client = GroqClient(_make_settings(tmp_path), client=fake_sdk, sleep_fn=lambda _: None)

    with pytest.raises(GroqReviewError):
        client.generate_review("sys", "usr", use_memory=False)


def test_settings_caps_max_tokens_at_16384(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_MAX_TOKENS", "32768")
    settings = Settings.from_env(env_path=tmp_path / "nonexistent.env")
    assert settings.groq_max_tokens == 16384
