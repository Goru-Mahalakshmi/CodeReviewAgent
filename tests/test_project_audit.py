from pathlib import Path

from agent.project_audit import audit_project, format_audit_report
from integrations.band.adapter import HELP, handle_text


def test_audit_detects_project_components(tmp_path):
    (tmp_path / "agent").mkdir()
    (tmp_path / "api").mkdir()
    (tmp_path / "agent" / "reviewer.py").write_text("# reviewer")
    (tmp_path / "agent" / "service.py").write_text("# service")
    (tmp_path / "api" / "main.py").write_text("# api")

    report = audit_project(tmp_path)

    assert report["project"] == tmp_path.name
    assert report["files_inspected"] == 3
    assert any("Review engine" in item for item in report["working_features"])
    assert any("Review service" in item for item in report["working_features"])


def test_audit_excludes_secrets_and_generated_files(tmp_path):
    (tmp_path / "agent").mkdir()
    (tmp_path / ".env").write_text("SECRET=do-not-read")
    (tmp_path / "agent" / "config.py").write_text("# safe")
    (tmp_path / "agent" / "credentials.py").write_text("# not a secret file")
    (tmp_path / ".cache").mkdir()
    (tmp_path / ".cache" / "cached.py").write_text("# generated")

    report = audit_project(tmp_path)

    assert report["files_inspected"] == 2
    assert ".env" not in str(report)
    assert "do-not-read" not in str(report)


def test_audit_does_not_modify_project_files(tmp_path):
    source = tmp_path / "app.py"
    source.write_text("print('unchanged')", encoding="utf-8")
    before = source.read_bytes()

    audit_project(tmp_path)

    assert source.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["app.py"]


def test_audit_report_contains_all_nine_sections(tmp_path):
    report = audit_project(tmp_path)
    formatted = format_audit_report(report)

    for section in (
        "A. WORKING FEATURES",
        "B. MISSING / INCOMPLETE FEATURES",
        "C. RISKS",
        "D. HINDSIGHT",
        "E. BAND INTEGRATION",
        "F. UI / UX",
        "G. FILES TO CHANGE",
        "H. ROADMAP",
        "I. HACKATHON READINESS",
    ):
        assert section in formatted


def test_band_audit_project_command():
    reply = handle_text(object(), "audit project")

    assert reply.startswith("PROJECT AUDIT")
    assert "READ-ONLY STATIC INSPECTION" in reply
    assert "I. HACKATHON READINESS" in reply


def test_band_invalid_audit_command_returns_help():
    assert handle_text(object(), "audit") == HELP
