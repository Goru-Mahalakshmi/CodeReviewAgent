"""Thin Band adapter. Run: python -m integrations.band.adapter

Docs: https://docs.band.ai/quickstart
Signatures checked against band-sdk 9.3.0.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from band import Agent
from band.core import SimpleAdapter
from band.runtime.formatters import strip_leading_mentions

from agent.config import get_settings
from agent.service import ReviewService
from agent.project_audit import audit_project, format_audit_report

logger = logging.getLogger(__name__)

HELP = "Send: audit project | review pr-01 | accept pr-01-c1 | reject pr-01-c1 reason | or paste a diff."


def handle_text(service: ReviewService, text: str) -> str:
    """Turn one room message into a reply."""
    text = strip_leading_mentions(text or "").strip()

    if not text:
        return HELP

    words = text.split(maxsplit=2)

    try:
        # Handle pasted Git diffs.
        start = text.find("diff --git")

        if start >= 0:
            diff = text[start:].rstrip("`\n ") + "\n"
            result = service.review(True, diff=diff)
            return format_review(result)

        command = words[0].lower()

        # Run a read-only project audit.
        if command == "audit":
            if len(words) < 2 or words[1].lower() != "project":
                return HELP

            report = audit_project()
            return format_audit_report(report)

        # Review an existing pull request.
        if command == "review" and len(words) > 1:
            result = service.review(
                True,
                pr_id=words[1].lower(),
            )
            return format_review(result)

        # Record accept/reject feedback.
        if command in ("accept", "reject") and len(words) > 1:
            comment_id = words[1].lower()
            reason = words[2] if len(words) > 2 else None

            # Extract the PR id from the generated comment id.
            if "-c" not in comment_id:
                return f"Invalid comment ID: {comment_id}\n{HELP}"

            pr_id = comment_id.rsplit("-c", 1)[0]

            if not pr_id:
                return f"Invalid comment ID: {comment_id}\n{HELP}"

            saved = service.feedback(
                pr_id,
                comment_id,
                command == "accept",
                reason,
            )

            if not saved:
                return f"Feedback was not saved for {comment_id}. Please try again."

            return f"Saved: {command} {comment_id}"

        return HELP


    except Exception as exc:
        # Do not expose internal exception messages or credentials.
        logger.warning(
            "Band request failed: %s",
            type(exc).__name__,
        )
        return f"Could not complete that ({type(exc).__name__}). {HELP}"


def format_review(res: dict[str, Any]) -> str:
    """Format a review result as a readable Band message."""
    pr_id = res.get("pr_id", "unknown")
    memory_status = res.get("memory_status", "unknown")
    model_used = res.get("model_used", "unknown")
    summary = res.get("summary") or "No summary available."

    lines = [
        f"Review of {pr_id} (memory: {memory_status}, model: {model_used})",
        summary,
    ]

    comments = res.get("comments") or []

    for comment in comments:
        category = comment.get("category", "")

        # Escalations are displayed once in the ALERT section.
        if category == "team_escalation":
            continue

        comment_id = comment.get("id", "unknown")
        severity = comment.get("severity", "unknown")
        file = comment.get("file") or "unknown"
        line = comment.get("line")
        description = comment.get("comment") or ""

        location = f"{file}:{line}" if line is not None else file

        lines.append(f"- {comment_id} [{severity}] {location} {description}")

        memory_basis = comment.get("memory_basis")

        if memory_basis:
            lines.append(f"  memory: {memory_basis}")

    escalations = res.get("escalations") or []

    for alert in escalations:
        lines.append(f"ALERT: {alert}")

    return "\n".join(lines)


class ReviewAdapter(SimpleAdapter[list]):
    """Band adapter that delegates review work to ReviewService."""

    def __init__(self, service: ReviewService):
        super().__init__()
        self.service = service

    async def on_message(
        self,
        msg,
        tools,
        history,
        participants_msg,
        contacts_msg,
        *,
        is_session_bootstrap,
        room_id,
    ):
        reply = await asyncio.to_thread(
            handle_text,
            self.service,
            msg.content,
        )

        await tools.send_message(
            reply,
            mentions=[msg.sender_name or msg.sender_id],
        )


async def main() -> None:
    """Start the Band agent and reconnect after connection failures."""
    settings = get_settings()

    if not settings.band_agent_id or not settings.band_api_key:
        raise SystemExit("Set BAND_AGENT_ID and BAND_API_KEY in .env")

    service = ReviewService()
    delay = 2

    try:
        while True:
            try:
                agent = Agent.create(
                    adapter=ReviewAdapter(service),
                    agent_id=settings.band_agent_id,
                    api_key=settings.band_api_key,
                    ws_url=settings.band_ws_url,
                    rest_url=settings.band_rest_url,
                )

                await agent.run()

                # A normal return means the agent has stopped.
                return

            except asyncio.CancelledError:
                raise

            except Exception as exc:
                logger.warning(
                    "Band connection lost (%s); retrying in %ss",
                    type(exc).__name__,
                    delay,
                )

                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)

    finally:
        # Close SQLite and the service worker during shutdown.
        await asyncio.to_thread(service.close)


if __name__ == "__main__":
    asyncio.run(main())
