#!/usr/bin/env python3
"""Say where the content of theme images a store update has just added is.

scripts/sync_assets_to_theme.py copies the record store's logos into
theme/static/img/, where they are annexed again -- under another key, since
this repository uses MD5E and the store SHA256E.  When CI makes that copy
(scripts/store-update) the content of the new key is on the runner only.
But the same bytes are public on the store's own remotes, so this registers,
for the new key, the URLs at which those serve the store's key, and the URLs
the store itself has recorded for it (a logo taken from a project's own site
may be nowhere else yet).  `git annex get` then fetches the image from any of
them and checks it against the key.

Only URLs which answer, with the right size, are registered; an image with
none is an error, since nobody could build a pull request with it.

    python scripts/register_store_urls.py --annex-repo DIR FILE...

FILE: annexed files of this repository whose content is present.  The URLs
are recorded in the git-annex branch of DIR, which lets the caller keep them
apart from this clone's own location records.  Writes a Markdown list of
what it registered to stdout.  Standard library only.
"""
import argparse
import hashlib
import json
import http.client
import pathlib
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent.parent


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


def store_path():
    """The record store: the submodule of this repository."""
    return run("git", "config", "-f", ".gitmodules", "--get-regexp",
               r"^submodule\..*\.path$").split()[1]


def http_remotes(store):
    """URLs of the store's remotes git-annex gets content from over HTTP."""
    out = []
    for line in run("git", "config", "--get-regexp", r"^remote\..*\.url$",
                    cwd=store).splitlines():
        name, url = line.split(" ", 1)
        name = name[len("remote."):-len(".url")]
        ignored = subprocess.run(
            ["git", "config", "--type=bool", f"remote.{name}.annex-ignore"],
            cwd=store, capture_output=True, text=True).stdout.strip() == "true"
        if url.startswith(("http://", "https://")) and not ignored:
            out.append(url.rstrip("/"))
    return out


def candidate_urls(remotes, key, hashdirs):
    """Where a git remote serves a key: bare and non-bare lay it out differently."""
    return [f"{r}/annex/objects/{h}{key}/{key}" for r in remotes for h in hashdirs]


def recorded_urls(store, key):
    """HTTP URLs the store's git-annex branch has for a key (its web remote)."""
    # not run(): whereis fails for a key with no known copy, and still answers
    out = subprocess.run(["git", "annex", "whereis", "--json", "--key", key],
                         cwd=store, capture_output=True, text=True).stdout
    where = json.loads(out) if out.strip() else {}
    return [u for w in where.get("whereis", []) + where.get("untrusted", [])
            for u in w.get("urls", [])
            if u.startswith(("http://", "https://"))]


def answers(url, size, sized=False):
    """Does `url` serve something of `size` bytes?

    sized: the answer must state its size -- for a URL of somebody else's
    site, whose "not found" may well be a 200 of unstated length.
    """
    req = urllib.request.Request(url, method="HEAD",
                                 headers={"User-Agent": "con-store-update"})
    for attempt in (1, 2):          # the hosts have spells of 502s
        try:
            with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310
                n = r.headers.get("Content-Length")
                return r.status == 200 and (int(n) == size if n else not sized)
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
    ap.add_argument("--annex-repo", required=True,
                    help="repository whose git-annex branch gets the URLs")
    ap.add_argument("files", nargs="+")
    a = ap.parse_args()
    store = HERE / store_path()
    remotes = http_remotes(store)
    known = store_files(store)
    failed = []
    for f in a.files:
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
        hashdirs = [run("git", "annex", "examinekey", f"--format=${{{h}}}", skey, cwd=store)
                    for h in ("hashdirlower", "hashdirmixed")]
        ours = candidate_urls(remotes, skey, hashdirs)
        urls = [u for u in dict.fromkeys(ours + recorded_urls(store, skey))
                if answers(u, size, sized=u not in ours)]
        if not urls:
            failed.append(f"{f}: neither the store's remotes nor the URLs it has "
                          f"recorded serve `{src}` yet")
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
