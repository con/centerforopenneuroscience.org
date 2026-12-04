"""The helpers of the scheduled store update (.github/workflows/store-update.yaml)."""
import pathlib
import subprocess
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "scripts"))

import register_store_urls  # noqa: E402
import site_update_report  # noqa: E402

pytestmark = pytest.mark.ai_generated


def test_text_lines_keep_the_heading_and_drop_markup():
    lines = site_update_report.text_lines(
        "<h2>DANDI</h2><p>5 <b>publications</b></p><script>x()</script>"
        "<h2>Other</h2><ul><li>one</li><li>two</li></ul>")
    assert ("5 publications", "DANDI") in lines
    assert [t for t, h in lines if h == "Other"][-2:] == ["one", "two"]
    assert not any("x()" in t for t, _ in lines)


def test_report_of_a_revision_against_itself(tmp_path):
    out = subprocess.run(
        [sys.executable, str(HERE / "scripts/site_update_report.py"),
         "--base", "HEAD", "--head", "HEAD", "--production", "production is the same"],
        cwd=HERE, check=True, capture_output=True, text=True).stdout
    assert "Compared with `HEAD`; production is the same." in out
    assert "No page changed." in out
    assert "### Images\n\n- none" in out


def test_candidate_urls():
    key = "SHA256E-s3--abc.png"
    dsdl, hub = register_store_urls.candidate_urls(
        key, "Xy/Z0/", "0123abc", "content/projects/a b/logo.png")
    assert dsdl.endswith(f"/sourcedata/con-site-specific/.git/annex/objects/Xy/Z0/{key}/{key}")
    assert hub.endswith("/con/con-site-specific/media/commit/0123abc/content/projects/a%20b/logo.png")
