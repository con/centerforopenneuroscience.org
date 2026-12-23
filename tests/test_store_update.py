"""The scheduled store update: scripts/store-update and its helpers."""
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "scripts"))

import register_store_urls  # noqa: E402
import site_update_report  # noqa: E402

pytestmark = pytest.mark.ai_generated


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def test_the_store_is_what_gitmodules_says():
    assert (HERE / site_update_report.STORE / "..").resolve() == (HERE / "sourcedata").resolve()
    assert site_update_report.STORE_WEB.startswith("https://")
    assert register_store_urls.store_path() == site_update_report.STORE


def test_text_lines_keep_the_heading_and_drop_markup():
    lines = site_update_report.text_lines(
        "<h2>DANDI</h2><p>5 <b>publications</b></p><script>x()</script>"
        "<h2>Other</h2><ul><li>one</li><li>two</li></ul>")
    assert ("5 publications", "DANDI") in lines
    assert [t for t, h in lines if h == "Other"][-2:] == ["one", "two"]
    assert not any("x()" in t for t, _ in lines)


def test_report_of_a_revision_against_itself():
    out = subprocess.run(
        [sys.executable, str(HERE / "scripts/site_update_report.py"),
         "--base", "HEAD", "--head", "HEAD"],
        cwd=HERE, check=True, capture_output=True, text=True).stdout
    assert "compared with `HEAD`" in out
    assert "No page changed." in out
    assert "### Images\n\n- none" in out


def test_candidate_urls_cover_both_layouts_of_every_remote():
    urls = register_store_urls.candidate_urls(
        ["https://a.example/r.git", "https://b.example/r/.git"], "K", ["ab/cd/", "Xy/Z0/"])
    assert urls == ["https://a.example/r.git/annex/objects/ab/cd/K/K",
                    "https://a.example/r.git/annex/objects/Xy/Z0/K/K",
                    "https://b.example/r/.git/annex/objects/ab/cd/K/K",
                    "https://b.example/r/.git/annex/objects/Xy/Z0/K/K"]


@pytest.mark.skipif(not shutil.which("git-annex"), reason="needs git-annex")
def test_recorded_urls_are_the_http_ones_the_store_has_for_a_key(tmp_path):
    key = "SHA256E-s3--ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad.png"
    git("init", "-q", str(tmp_path), cwd=tmp_path)
    git("annex", "init", "-q", "store", cwd=tmp_path)
    assert register_store_urls.recorded_urls(tmp_path, key) == []
    for url in ("https://example.org/logo.png", "https://example.net/l.png"):
        git("annex", "registerurl", key, url, cwd=tmp_path)
    assert sorted(register_store_urls.recorded_urls(tmp_path, key)) == [
        "https://example.net/l.png", "https://example.org/logo.png"]


@pytest.mark.skipif(not shutil.which("git-annex"), reason="needs git-annex")
@pytest.mark.parametrize("diverged", [False, True])
def test_fold_merges_the_update_s_urls_into_git_annex(tmp_path, diverged):
    """`store-update fold`: store-update/git-annex ends up in git-annex, and goes."""
    key, url = "MD5E-s3--900150983cd24fb0d6963f7d28e17f72.png", "https://example.org/abc.png"
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    git("init", "-q", "--bare", str(origin), cwd=tmp_path)
    git("clone", "-q", str(origin), str(work), cwd=tmp_path)
    for k, v in (("user.name", "t"), ("user.email", "t@example.org")):
        git("config", k, v, cwd=work)
    shutil.copy(HERE / ".gitmodules", work)
    git("add", ".gitmodules", cwd=work)
    git("commit", "-q", "-m", "init", cwd=work)
    git("annex", "init", "-q", "work", cwd=work)
    git("push", "-q", "origin", "HEAD:refs/heads/master", "git-annex", cwd=work)
    # the update's branch: git-annex plus a URL
    git("annex", "registerurl", key, url, cwd=work)
    git("push", "-q", "origin", "git-annex:refs/heads/store-update/git-annex", cwd=work)
    if diverged:    # meanwhile git-annex itself got something else
        other = tmp_path / "other"
        git("clone", "-q", str(origin), str(other), cwd=tmp_path)
        for k, v in (("user.name", "t"), ("user.email", "t@example.org")):
            git("config", k, v, cwd=other)
        git("annex", "init", "-q", "other", cwd=other)
        git("annex", "registerurl", "MD5E-s1--x.png", "https://example.org/x.png", cwd=other)
        git("push", "-q", "origin", "git-annex", cwd=other)
    fresh = tmp_path / "fresh"
    git("clone", "-q", str(origin), str(fresh), cwd=tmp_path)
    subprocess.run([str(HERE / "scripts/store-update"), "fold"], cwd=fresh, check=True,
                   env={"PATH": os.environ["PATH"], "RUNNER_TEMP": str(tmp_path / "rt"),
                        "HOME": str(tmp_path)})     # no identity but the script's own
    refs = git("for-each-ref", "--format=%(refname)", cwd=origin).split()
    assert "refs/heads/store-update/git-annex" not in refs
    logs = git("grep", "-l", "-F", url, "refs/heads/git-annex", cwd=origin)
    assert key in logs
    if diverged:
        assert git("grep", "-l", "-F", "https://example.org/x.png", "refs/heads/git-annex", cwd=origin)
