"""Groq LLM client with structured outputs, retries, model fallback, and JSON repair."""

from __future__ import annotations

import json
import logging
import random
import re
import time
from typing import Any, Callable

from groq import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    BadRequestError,
    Groq,
    InternalServerError,
    NotFoundError,
    RateLimitError,
)
from pydantic import ValidationError

from agent.config import MAX_COMPLETION_TOKENS_CAP, Settings
from agent.models import ReviewOutput
from agent.prompts import REVIEW_JSON_SCHEMA

logger = logging.getLogger(__name__)

# Verified against Groq Structured Outputs docs (strict json_schema support).
STRICT_JSON_SCHEMA_MODELS: frozenset[str] = frozenset(
    {
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
    }
)

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.MULTILINE)
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


class GroqReviewError(RuntimeError):
    """Raised when primary, fallback, and last-resort Groq models all fail."""


def strip_thinking_and_fences(raw_text: str) -> str:
    """Remove Qwen/reasoning `<think>` blocks and markdown code fences."""
    cleaned = _THINK_BLOCK_RE.sub("", raw_text or "").strip()
    cleaned = _CODE_FENCE_RE.sub("", cleaned).strip()
    return cleaned


def repair_json_text(raw_text: str) -> str:
    """Attempt deterministic repair of common malformed LLM JSON output."""
    text = strip_thinking_and_fences(raw_text)
    if not text:
        raise ValueError("Empty response text cannot be repaired into JSON")

    start = text.find("{")
    if start == -1:
        raise ValueError("No JSON object opening brace found in model output")
    text = text[start:]

    end = text.rfind("}")
    if end != -1:
        candidate = text[: end + 1]
        candidate = _TRAILING_COMMA_RE.sub(r"\1", candidate)
        try:
            json.loads(candidate)
            return candidate
        except json.JSONDecodeError:
            text = candidate

    text = _TRAILING_COMMA_RE.sub(r"\1", text)
    text = _escape_unescaped_control_chars(text)

    open_braces = 0
    open_brackets = 0
    in_string = False
    escaped = False
    for ch in text:
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_string:
            escaped = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if not in_string:
            if ch == "{":
                open_braces += 1
            elif ch == "}":
                open_braces = max(0, open_braces - 1)
            elif ch == "[":
                open_brackets += 1
            elif ch == "]":
                open_brackets = max(0, open_brackets - 1)

    if in_string:
        text += '"'
    text = text.rstrip(", \t\r\n")
    text += "]" * open_brackets + "}" * open_braces
    text = _TRAILING_COMMA_RE.sub(r"\1", text)
    return text


def _escape_unescaped_control_chars(text: str) -> str:
    """Escape raw newlines/tabs inside JSON strings."""
    out: list[str] = []
    in_string = False
    escaped = False
    for ch in text:
        if escaped:
            out.append(ch)
            escaped = False
            continue
        if ch == "\\" and in_string:
            out.append(ch)
            escaped = True
            continue
        if ch == '"':
            in_string = not in_string
            out.append(ch)
            continue
        if in_string and ch == "\n":
            out.append("\\n")
        elif in_string and ch == "\r":
            out.append("\\r")
        elif in_string and ch == "\t":
            out.append("\\t")
        else:
            out.append(ch)
    return "".join(out)


def parse_review_payload(
    raw_text: str,
    *,
    model_used: str,
    memory_enabled: bool,
) -> ReviewOutput:
    """Parse (or repair and parse) a raw LLM JSON payload into `ReviewOutput`."""
    cleaned = strip_thinking_and_fences(raw_text)
    data: dict[str, Any] | None = None

    try:
        loaded = json.loads(cleaned)
        if isinstance(loaded, dict):
            data = loaded
    except json.JSONDecodeError as exc:
        logger.warning("Direct JSON parse failed (%s); attempting JSON repair.", exc)

    if data is None:
        repaired = repair_json_text(raw_text)
        loaded = json.loads(repaired)
        if not isinstance(loaded, dict):
            raise ValueError("Repaired JSON root must be an object")
        data = loaded
        logger.info("Successfully repaired malformed JSON from model=%s", model_used)

    if "summary" not in data or not isinstance(data.get("summary"), str):
        data["summary"] = "Automated PR review completed."
    if "comments" not in data or not isinstance(data.get("comments"), list):
        data["comments"] = []

    valid_comments = []
    for idx, item in enumerate(data["comments"]):
        if not isinstance(item, dict):
            logger.warning("Skipping non-dict review comment at index %d", idx)
            continue
        normalized = {
            "file": str(item.get("file") or "unknown"),
            "line": item.get("line") if isinstance(item.get("line"), int) else None,
            "severity": item.get("severity") or "medium",
            "category": str(item.get("category") or "maintainability"),
            "comment": str(item.get("comment") or "").strip(),
            "suggested_fix": str(item.get("suggested_fix") or "").strip(),
            "memory_basis": str(item.get("memory_basis") or "").strip()
            if memory_enabled
            else "",
        }
        if not normalized["comment"]:
            continue
        valid_comments.append(normalized)

    try:
        return ReviewOutput(
            summary=data["summary"].strip(),
            comments=valid_comments,
            model_used=model_used,
            memory_enabled=memory_enabled,
        )
    except ValidationError as exc:
        raise ValueError(f"Review payload failed schema validation: {exc}") from exc


def _extract_failed_generation(exc: Exception) -> str | None:
    """Extract Groq `failed_generation` text from BadRequestError body if present."""
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            failed = err.get("failed_generation")
            if isinstance(failed, str) and failed.strip():
                return failed
    return None


class GroqClient:
    """Resilient Groq client with structured outputs, retries, 3-tier fallback, and JSON repair."""

    def __init__(
        self,
        settings: Settings,
        *,
        client: Groq | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings
        self._client = client
        self._sleep = sleep_fn

    def _get_client(self) -> Groq:
        if self._client is None:
            if not self.settings.groq_api_key:
                raise GroqReviewError(
                    "GROQ_API_KEY is not set. Add it to your .env file."
                )
            self._client = Groq(api_key=self.settings.groq_api_key)
        return self._client

    def _candidate_models(self) -> list[str]:
        """Return ordered unique models: primary -> fallback -> last-resort."""
        candidates = [
            self.settings.groq_model,
            self.settings.groq_fallback_model,
            self.settings.groq_last_resort_model,
        ]
        ordered: list[str] = []
        for model in candidates:
            if model and model not in ordered:
                ordered.append(model)
        return ordered

    def generate_review(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        use_memory: bool,
    ) -> ReviewOutput:
        """Call primary model, then fallback, then last-resort model if needed."""
        models_to_try = self._candidate_models()
        errors: list[str] = []

        for idx, model in enumerate(models_to_try):
            if idx == 1:
                logger.warning(
                    "Falling back to secondary Groq model=%s after primary failure.",
                    model,
                )
            elif idx == 2:
                logger.warning(
                    "Falling back to last-resort Groq model=%s after primary and fallback failures.",
                    model,
                )
            try:
                result = self._call_model_with_retries(
                    model=model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    use_memory=use_memory,
                )
                logger.info(
                    "Groq review generated successfully by model=%s (comments=%d, memory_enabled=%s)",
                    result.model_used,
                    len(result.comments),
                    use_memory,
                )
                return result
            except Exception as exc:
                logger.error("Model=%s failed: %s", model, exc)
                errors.append(f"{model}: {exc}")

        raise GroqReviewError(
            "All configured Groq models failed to return a valid review: "
            + " | ".join(errors)
        )

    def _call_model_with_retries(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        use_memory: bool,
    ) -> ReviewOutput:
        client = self._get_client()
        use_strict_schema = model in STRICT_JSON_SCHEMA_MODELS
        max_attempts = max(1, self.settings.max_retries)
        max_tokens = min(max(256, self.settings.groq_max_tokens), MAX_COMPLETION_TOKENS_CAP)

        last_exc: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            response_format: dict[str, Any] = (
                {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "pr_review",
                        "strict": True,
                        "schema": REVIEW_JSON_SCHEMA,
                    },
                }
                if use_strict_schema
                else {"type": "json_object"}
            )

            try:
                logger.info(
                    "Calling Groq model=%s (attempt %d/%d, response_format=%s, max_tokens=%d)",
                    model,
                    attempt,
                    max_attempts,
                    response_format["type"],
                    max_tokens,
                )
                completion = client.chat.completions.create(
                    model=model,
                    temperature=0.1,
                    max_tokens=max_tokens,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    response_format=response_format,
                )
                raw_content = self._extract_message_content(completion)
                return parse_review_payload(
                    raw_content,
                    model_used=model,
                    memory_enabled=use_memory,
                )
            except NotFoundError:
                # Non-existent / invalid model ID should immediately escalate to fallback.
                raise
            except BadRequestError as exc:
                last_exc = exc
                msg = str(exc).lower()
                if use_strict_schema and (
                    "json_schema" in msg or "response_format" in msg or "not supported" in msg
                ):
                    logger.warning(
                        "Model=%s rejected strict json_schema; downgrading to json_object.",
                        model,
                    )
                    use_strict_schema = False
                    continue

                failed_gen = _extract_failed_generation(exc)
                if failed_gen:
                    logger.warning(
                        "Groq returned failed_generation on model=%s; attempting JSON repair.",
                        model,
                    )
                    try:
                        return parse_review_payload(
                            failed_gen,
                            model_used=model,
                            memory_enabled=use_memory,
                        )
                    except Exception as repair_exc:
                        logger.warning("Repair of failed_generation failed: %s", repair_exc)

                if attempt < max_attempts:
                    self._backoff(attempt, reason=f"BadRequestError: {exc}")
                    continue
                raise
            except (
                RateLimitError,
                APIConnectionError,
                APITimeoutError,
                InternalServerError,
                APIStatusError,
                json.JSONDecodeError,
                ValueError,
            ) as exc:
                last_exc = exc
                if (
                    isinstance(exc, APIStatusError)
                    and exc.status_code not in {408, 409, 429}
                    and exc.status_code < 500
                ):
                    raise
                if attempt < max_attempts:
                    self._backoff(attempt, reason=str(exc))
                    continue
                raise

        assert last_exc is not None
        raise last_exc

    @staticmethod
    def _extract_message_content(completion: Any) -> str:
        """Extract assistant text or tool call arguments from Groq completion."""
        choices = getattr(completion, "choices", None) or []
        if not choices:
            raise ValueError("Groq completion contained no choices")
        message = choices[0].message
        tool_calls = getattr(message, "tool_calls", None)
        if tool_calls:
            fn = getattr(tool_calls[0], "function", None)
            args = getattr(fn, "arguments", None) if fn else None
            if isinstance(args, str) and args.strip():
                return args
        content = getattr(message, "content", None)
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Groq completion message content was empty")
        return content

    def _backoff(self, attempt: int, *, reason: str) -> None:
        delay = self.settings.base_backoff_seconds * (2 ** (attempt - 1))
        delay += random.uniform(0.0, 0.25)
        logger.warning(
            "Retrying Groq call in %.2fs after attempt %d error: %s",
            delay,
            attempt,
            reason,
        )
        self._sleep(delay)
