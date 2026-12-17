"""Tests for unified diff parser and edge cases."""

from agent.diff_parser import detect_language, is_non_code_file, parse_unified_diff


def test_empty_diff() -> None:
    parsed = parse_unified_diff("   \n\t ")
    assert parsed.is_empty is True
    assert parsed.code_files == []
    assert parsed.rendered_code_diff == ""


def test_non_code_and_binary_files_filtered() -> None:
    diff = """diff --git a/assets/logo.png b/assets/logo.png
Binary files a/assets/logo.png and b/assets/logo.png differ
diff --git a/package-lock.json b/package-lock.json
index 111..222 100644
--- a/package-lock.json
+++ b/package-lock.json
@@ -1,2 +1,2 @@
-  "version": "1.0.0"
+  "version": "1.0.1"
diff --git a/services/payments/charge.py b/services/payments/charge.py
index 333..444 100644
--- a/services/payments/charge.py
+++ b/services/payments/charge.py
@@ -10,2 +10,4 @@ def charge_card(order):
+    if order.get("amount") is None:
+        raise ValueError("missing amount")
     return True
"""
    parsed = parse_unified_diff(diff)
    assert parsed.is_empty is False
    assert [f.path for f in parsed.skipped_files] == [
        "assets/logo.png",
        "package-lock.json",
    ]
    assert [f.path for f in parsed.code_files] == ["services/payments/charge.py"]
    assert parsed.languages == ["python"]
    assert "null_check_risk" in parsed.detected_patterns
    assert "services/payments/charge.py" in parsed.rendered_code_diff
    assert "package-lock.json" not in parsed.rendered_code_diff


def test_huge_diff_truncation_keeps_every_file() -> None:
    long_line = "+" + ("x = 1  # padding\n" * 120)
    diff = (
        "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,1 +1,120 @@\n"
        + long_line
        + "\ndiff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -1,1 +1,120 @@\n"
        + long_line
    )
    parsed = parse_unified_diff(diff, max_chars=1800)
    assert parsed.was_truncated is True
    assert len(parsed.code_files) == 2
    assert "a.py" in parsed.rendered_code_diff
    assert "b.py" in parsed.rendered_code_diff
    assert "truncated" in parsed.rendered_code_diff.lower()


def test_language_and_non_code_helpers() -> None:
    assert detect_language("app/routes/orders.py") == "python"
    assert detect_language("migrations/001.sql") == "sql"
    assert is_non_code_file("dist/app.min.js") is True
    assert is_non_code_file("src/orders.py") is False


def test_multifile_diff_without_git_header() -> None:
    diff = """--- a/one.py
+++ b/one.py
@@ -1,1 +1,2 @@
+x = 1
--- a/two.py
+++ b/two.py
@@ -1,1 +1,2 @@
+y = 2
"""
    parsed = parse_unified_diff(diff)
    assert [f.path for f in parsed.code_files] == ["one.py", "two.py"]

