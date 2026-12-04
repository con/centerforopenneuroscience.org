#!/usr/bin/env python3
"""Say where the content of a theme image a store update has just added is.

scripts/sync_assets_to_theme.py copies the record store's logos into
theme/static/img/, where they are annexed again -- under another key, since
this repository uses MD5E and the store SHA256E.  When CI makes that copy
(.github/workflows/store-update.yaml) the content of the new key is on the
runner only, and CI cannot write to datasets.datalad.org, from which
everybody else gets the theme's images.  But the same bytes are public where
the store keeps them, so this registers those URLs for the new key:

  - the store's copy on datasets.datalad.org, addressed by the store's key,
    so it does not depend on a commit;
  - CON's hub, which has the content as soon as the store is pushed there,
    addressed by the store's commit and path.

`git annex get` then fetches the image from either and checks it against
the MD5 in the key.  Only URLs which answer, with the right size, are
registered; an image with none is an error, since a pull request with it
could not be built by anybody.

    python scripts/register_store_urls.py --annex-repo DIR [FILE ...]

FILE: annexed files of this repository whose content is present (default:
those under theme/static/img which datasets.datalad.org does not have).
The URLs are recorded in the git-annex branch of DIR (default: this
repository), which lets the caller keep them apart from this clone's own
location records.  Writes a Markdown list of what it registered to stdout.
Standard library only.
"""
import argparse
import hashlib
import http.client
import pathlib
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent.parent
STORE = "sourcedata/con-site-specific"
STORE_DSDL = ("https://datasets.datalad.org/centerforopenneuroscience/con.org/"
              "sourcedata/con-site-specific")
STORE_HUB = "https://hub.centerforopenneuroscience.org/con/con-site-specific"
REMOTE = "datasets.datalad.org"


def run(*cmd, cwd=HERE):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if r.returncode:
        sys.stderr.write(r.stderr)
        sys.exit(f"error: {' '.join(cmd)} failed")
    return r.stdout


def md5(path):
    h = hashlib.md5()           # noqa: S324 -- an identifier, as in the key
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def candidate_urls(store_key, hashdir, store_commit, store_path):
    """Where the store's copy of a file is public, most stable first."""
    return [
        f"{STORE_DSDL}/.git/annex/objects/{hashdir}{store_key}/{store_key}",
        f"{STORE_HUB}/media/commit/{store_commit}/{urllib.parse.quote(store_path)}",
    ]


def answers(url, size):
    """Does `url` serve something of `size` bytes?"""
    req = urllib.request.Request(url, method="HEAD",
                                 headers={"User-Agent": "con-store-update"})
    for attempt in (1, 2):          # either host has spells of 502s
        try:
            with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310
                n = r.headers.get("Content-Length")
                return r.status == 200 and (n is None or int(n) == size)
        except urllib.error.HTTPError as e:
            if e.code < 500:
                return False
        except (OSError, http.client.HTTPException, ValueError):
            pass
        if attempt == 1:
            time.sleep(10)
    return False


def store_files(store):
    """(size, md5) -> path within the store, of every present file of its content/."""
    out = {}
    for path in run("git", "annex", "find", "--in=here", "content", cwd=store).splitlines():
        p = store / path
        out[(p.stat().st_size, md5(p))] = path
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--annex-repo", default=str(HERE),
                    help="repository whose git-annex branch gets the URLs")
    ap.add_argument("--store", default=str(HERE / STORE))
    ap.add_argument("files", nargs="*")
    a = ap.parse_args()
    store = pathlib.Path(a.store)

    files = a.files or run("git", "annex", "find", "--not", f"--in={REMOTE}",
                           "theme/static/img").splitlines()
    if not files:
        return 0
    known = store_files(store)
    commit = run("git", "rev-parse", "HEAD", cwd=store).strip()
    failed = []
    for f in files:
        key = run("git", "annex", "lookupkey", f).strip()
        p = HERE / f
        if not p.exists():
            failed.append(f"{f}: its content is not here")
            continue
        size = p.stat().st_size
        src = known.get((size, md5(p)))
        if src is None:
            failed.append(f"{f}: no file of the store's content/ has these bytes")
            continue
        skey = run("git", "annex", "lookupkey", src, cwd=store).strip()
        hashdir = run("git", "annex", "examinekey", "--format=${hashdirmixed}",
                      skey, cwd=store)
        urls = [u for u in candidate_urls(skey, hashdir, commit, src) if answers(u, size)]
        if not urls:
            failed.append(f"{f}: the store's `{src}` is not public yet "
                          f"(neither on {REMOTE} nor on CON's hub)")
            continue
        for u in urls:
            run("git", "annex", "registerurl", key, u, cwd=a.annex_repo)
        print(f"- `{f}`: " + ", ".join(f"[{urllib.parse.urlsplit(u).hostname}]({u})"
                                        for u in urls))
    for line in failed:
        print(f"error: {line}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
