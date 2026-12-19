"""FastAPI app. Run: python -m uvicorn api.main:app --port 8000"""

import logging
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator

from agent.service import ReviewService

logger = logging.getLogger(__name__)
MAX_DIFF_CHARS = 200_000

app = FastAPI(title="CodeReviewAgent")


class ReviewRequest(BaseModel):
    """Review a stored PR (`pr_id`) or a pasted `diff`. One of the two is required."""

    pr_id: str | None = None
    diff: str | None = Field(default=None, max_length=MAX_DIFF_CHARS)
    use_memory: bool = True

    @model_validator(mode="after")
    def need_pr_or_diff(self) -> "ReviewRequest":
        if not (self.pr_id or (self.diff and self.diff.strip())):
            raise ValueError("send a pr_id or a diff")
        return self


class FeedbackRequest(BaseModel):
    pr_id: str
    comment_id: str
    accepted: bool
    reason: str | None = None


@lru_cache(maxsize=1)
def service() -> ReviewService:
    return ReviewService()


def call(fn):
    try:
        return fn()
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except Exception as exc:
        logger.exception("request failed")
        raise HTTPException(502, f"{type(exc).__name__}: review service failed") from exc


@app.post("/review")
def review(req: ReviewRequest):
    return call(lambda: service().review(req.use_memory, req.pr_id, req.diff))


@app.get("/prs")
def prs():
    keys = ("pr_id", "title", "author", "files_changed")
    return call(lambda: [{k: p[k] for k in keys} for p in service().prs()])


@app.post("/feedback")
def feedback(req: FeedbackRequest):
    return call(lambda: {"ok": service().feedback(req.pr_id, req.comment_id, req.accepted, req.reason)})


@app.get("/learned")
def learned():
    return call(lambda: service().learned())


@app.get("/metrics")
def metrics():
    return call(lambda: service().metrics())


app.mount("/", StaticFiles(directory=Path(__file__).resolve().parent.parent / "dashboard", html=True))
