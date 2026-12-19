"""Offline tests for the pre-demo checklist."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import preflight  # noqa: E402

GOOD = dict(
    groq_api_key="gsk_real",
    hindsight_api_key="hs_real",
    band_agent_id="agent-1",
    band_api_key="band-key",
    groq_model="m1",
    groq_fallback_model="m2",
    groq_last_resort_model="m3",
)


def _run(tmp_path, models=None, band=True, **overrides):
    pr_dir = tmp_path / "prs"
    pr_dir.mkdir(exist_ok=True)
    return {
        c.name: c
        for c in preflight.run_checks(
            SimpleNamespace(**{**GOOD, **overrides}),
            env_exists=True,
            groq_models=models,
            band_installed=band,
            pr_dir=pr_dir,
            bank_file=tmp_path / "bank.txt",
        )
    }


def test_placeholders_and_blanks_count_as_unset():
    assert not preflight.is_set("your_groq_api_key_here")
    assert not preflight.is_set("   ")
    assert not preflight.is_set(None)
    assert preflight.is_set("gsk_abc")


def test_missing_keys_fail_but_band_is_only_a_warning(tmp_path):
    checks = _run(tmp_path, groq_api_key="your_groq_api_key_here", band_agent_id="")
    assert not checks["GROQ_API_KEY"].ok and checks["GROQ_API_KEY"].required
    assert checks["HINDSIGHT_API_KEY"].ok
    assert not checks["Band credentials"].ok and not checks["Band credentials"].required


def test_groq_models_must_all_be_listed(tmp_path):
    assert _run(tmp_path, models={"m1", "m2", "m3"})["Groq models listed"].ok
    result = _run(tmp_path, models={"m1"})["Groq models listed"]
    assert not result.ok and "m2" in result.detail and "m3" in result.detail
    assert _run(tmp_path, models=None)["Groq models listed"].detail == "skipped"


def test_dataset_counts_only_valid_pr_files(tmp_path):
    pr_dir = tmp_path / "prs"
    pr_dir.mkdir()
    (pr_dir / "pr-01.json").write_text(json.dumps({key: 1 for key in preflight.PR_KEYS}), encoding="utf-8")
    (pr_dir / "pr-02.json").write_text("not json", encoding="utf-8")
    (pr_dir / "pr-03.json").write_text(json.dumps({"pr_id": "pr-03"}), encoding="utf-8")
    assert preflight.count_valid_prs(pr_dir) == 1
    assert not _run(tmp_path)["Synthetic PRs"].ok


def test_real_dataset_and_output_never_contains_key_values(tmp_path):
    assert preflight.count_valid_prs(ROOT / "data" / "prs") == 18
    text = preflight.render(list(_run(tmp_path, models={"m1", "m2", "m3"}).values()))
    assert "gsk_real" not in text and "hs_real" not in text and "band-key" not in text
