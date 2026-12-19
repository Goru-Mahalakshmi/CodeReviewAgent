"""API, service and Band command tests with a fake reviewer (no network)."""

from fastapi.testclient import TestClient

from agent.models import ReviewComment, ReviewOutput
from agent.service import ReviewService
from api import main
from integrations.band.adapter import HELP, handle_text


class Fake:
    def review_pr(self, pr, **kwargs):
        c = ReviewComment(file="payments/a.py", line=1, comment="check amount")
        return ReviewOutput(summary="s", comments=[c], model_used="m", memory_status="active")

    def record_feedback(self, *args, **kwargs):
        return {"success": True}


def test_api_and_band_commands(tmp_path, monkeypatch):
    service = ReviewService(Fake(), tmp_path / "t.db", bank="b")
    monkeypatch.setattr(main, "service", lambda: service)
    client = TestClient(main.app)
    assert len(client.get("/prs").json()) == 18
    res = client.post("/review", json={"pr_id": "pr-01"}).json()
    assert res["comments"][0]["id"] == "pr-01-c1"
    body = {"pr_id": "pr-01", "comment_id": "pr-01-c1", "accepted": True}
    assert client.post("/feedback", json=body).json() == {"ok": True}
    assert client.get("/metrics").json()["prs"][0]["acceptance_rate"] == 1.0
    assert client.post("/review", json={"pr_id": "nope"}).status_code == 404
    assert client.get("/").status_code == 200
    assert "pr-02-c1" in handle_text(service, "review pr-02")
    assert handle_text(service, "reject pr-02-c1 noisy") == "Saved: reject pr-02-c1"
    assert handle_text(service, "hello") == HELP
