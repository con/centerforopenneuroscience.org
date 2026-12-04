#!/usr/bin/env python3
"""Describe, for a reviewer, what a record-store update changes on the site.

The pages are generated from sourcedata/con-site-specific and committed, so
the difference between two commits of this repo IS the difference between
two renderings.  This turns `git diff BASE HEAD` into a Markdown report:

  1. the store's own commits between the two pins (what the authors meant);
  2. entities added, removed or relabelled in content/graph/graph.json,
     publications added or removed (theme/static/data/publications.json),
     images added, removed or replaced;
  3. the visible text of every changed page, as a line diff (markup stripped,
     so a reviewer reads words, not attributes); a change only in markup is
     counted, not shown;
  4. `git diff --stat`.

Standard library only; reads git, writes Markdown to stdout.  No network.

    python scripts/site_update_report.py --base origin/master --head HEAD \
        [--preview-url URL] [--run-url URL] [--production TEXT] \
        [--image-urls FILE] [--max-chars 60000]

--production and --image-urls carry what only the workflow knows
(.github/workflows/store-update.yaml): whether production still serves what
the base renders, and where the content of newly added images was found.
"""
import argparse
import difflib
import html
import html.parser
import json
import subprocess
import sys

STORE = "sourcedata/con-site-specific"
STORE_WEB = "https://github.com/ORINOCO-Lite/con-site-specific"
GRAPH = "content/graph/graph.json"
PUBS = "theme/static/data/publications.json"
BLOCK = {"p", "div", "li", "ul", "ol", "tr", "td", "th", "br", "summary",
         "details", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6",
         "dt", "dd", "table", "header", "footer", "nav"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}


def git(*args, cwd="."):
    return subprocess.run(["git", "-C", cwd, *args], check=True,
                          capture_output=True, text=True).stdout


def show(rev, path):
    try:
        return git("show", f"{rev}:{path}")
    except subprocess.CalledProcessError:
        return None             # absent at that revision


class _Text(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip = [""], 0
        self.heads, self.inhead, self.head = [""], False, ""

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        if tag in BLOCK:
            self._newline()
        if tag in HEADINGS:
            self.inhead, self.head = True, ""

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip -= 1
        if tag in HEADINGS:
            self.inhead = False
        if tag in BLOCK:
            self._newline()

    def _newline(self):
        self.out.append("")
        self.heads.append(" ".join(self.head.split()))

    def handle_data(self, data):
        if not self.skip:
            self.out[-1] += data
            if self.inhead:
                self.head += data


def text_lines(markup):
    """The visible text, one line per block, each with its section heading."""
    p = _Text()
    p.feed(markup or "")
    p.close()
    return [(" ".join(s.split()), h) for s, h in zip(p.out, p.heads) if s.strip()]


def store_section(base, head):
    old = git("rev-parse", f"{base}:{STORE}").strip()
    new = git("rev-parse", f"{head}:{STORE}").strip()
    out = [f"### Record store: `{old[:7]}` -> `{new[:7]}` "
           f"([compare]({STORE_WEB}/compare/{old}...{new}))", ""]
    try:
        log = git("log", "--first-parent", "--format=%h%x09%ad%x09%an%x09%s",
                  "--date=short", f"{old}..{new}", cwd=STORE)
        for line in log.splitlines():
            h, d, a, s = line.split("\t", 3)
            # Their words, in a description GitHub renders for this
            # repository: as code, so that "#12" links nowhere, "@name"
            # notifies nobody and markup stays text.
            s = s.replace("`", "'")
            a = html.escape(a.replace("@", "@ "))
            out.append(f"- [`{h}`]({STORE_WEB}/commit/{h}) {d} {a}: `{s}`")
    except subprocess.CalledProcessError:
        out.append("- (store history not available in this checkout)")
    return out


def graph_section(base, head):
    def load(rev):
        t = show(rev, GRAPH)
        return json.loads(t) if t else {"nodes": [], "edges": []}
    a, b = load(base), load(head)
    na = {n["id"]: n for n in a["nodes"]}
    nb = {n["id"]: n for n in b["nodes"]}
    ea = {(e["s"], e["type"], e["t"]) for e in a["edges"]}
    eb = {(e["s"], e["type"], e["t"]) for e in b["edges"]}
    out = []
    for verb, ids, src in (("added", nb.keys() - na.keys(), nb),
                           ("removed", na.keys() - nb.keys(), na)):
        for i in sorted(ids):
            n = src[i]
            out.append(f"- {verb} {n.get('type', '?')}: **{n.get('label', i)}** (`{i}`)")
    for i in sorted(na.keys() & nb.keys()):
        if na[i] != nb[i]:
            keys = sorted(k for k in na[i].keys() | nb[i].keys()
                          if na[i].get(k) != nb[i].get(k))
            out.append(f"- changed {nb[i].get('type', '?')}: **{nb[i].get('label', i)}**"
                       f" ({', '.join(keys)})")
    if ea != eb:
        out.append(f"- links between entities: +{len(eb - ea)} / -{len(ea - eb)}")
    return out


def pubs_section(base, head):
    def titles(rev):
        t = show(rev, PUBS)
        if not t:
            return set()
        return {(p.get("type", ""), p.get("title", "")) for p in json.loads(t).get("publications", [])}
    a, b = titles(base), titles(head)
    return ([f"- new {k}: {t}" for k, t in sorted(b - a)]
            + [f"- gone {k}: {t}" for k, t in sorted(a - b)])


def images_section(base, head):
    out = []
    for line in git("diff", "--name-status", "--no-renames", base, head,
                    "--", "theme/static/img").splitlines():
        st, path = line.split("\t", 1)
        out.append(f"- {dict(A='added', D='removed', M='replaced', T='replaced').get(st, st)}: `{path}`")
    return out


def pages_section(base, head):
    out, markup_only = [], []
    changed = git("diff", "--name-only", base, head, "--", "content/pages",
                  "theme/templates/includes").split()
    for path in changed:
        ta, tb = text_lines(show(base, path)), text_lines(show(head, path))
        a, b = [t for t, _ in ta], [t for t, _ in tb]
        # autojunk off: "Search and filter them..." recurs in every
        # entry, and difflib would otherwise treat it as noise and
        # misalign the hunks around it
        d, where = [], None
        sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
        for op, i1, i2, j1, j2 in sm.get_opcodes():
            if op == "equal":
                continue
            # which entry: the heading the change sits under
            h = (ta[i1] if i1 < len(ta) else tb[j1] if j1 < len(tb) else ("", ""))[1]
            if h and h != where:
                d.append(f"@@ {h}")
                where = h
            d += [f"-{ln}" for ln in a[i1:i2]] + [f"+{ln}" for ln in b[j1:j2]]
        if not d:
            markup_only.append(path)
            continue
        out += [f"<details><summary><code>{path}</code>: {sum(ln[0] == '+' for ln in d)} "
                f"line(s) added, {sum(ln[0] == '-' for ln in d)} removed</summary>",
                "", "```diff", *d, "```", "</details>", ""]
    if markup_only:
        out.append("Markup changed, visible text did not: "
                   + ", ".join(f"`{p}`" for p in markup_only))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="origin/master")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--preview-url")
    ap.add_argument("--run-url", help="the workflow run which made the update")
    ap.add_argument("--production", help="how production compares with the base")
    ap.add_argument("--image-urls", help="file listing where new images' content is")
    ap.add_argument("--max-chars", type=int, default=0,
                    help="truncate to this many characters (a PR body holds 65536)")
    a = ap.parse_args()

    md = ["## Site update from con-site-specific", ""]
    if a.preview_url:
        md += [f"Preview: {a.preview_url} (deployed by the preview workflow; "
               "compare with https://centerforopenneuroscience.org/)", ""]
    if a.production:
        md += [f"Compared with `{a.base.removeprefix('origin/')}`; {a.production}.", ""]
    md += store_section(a.base, a.head) + [""]
    for title, body in (("Entities (graph)", graph_section(a.base, a.head)),
                        ("Publications", pubs_section(a.base, a.head)),
                        ("Images", images_section(a.base, a.head))):
        md += [f"### {title}", ""] + (body or ["- none"]) + [""]
    if a.image_urls:
        with open(a.image_urls) as f:
            urls = f.read().strip()
        if urls:
            md += ["Until somebody copies them to datasets.datalad.org, `git annex get` "
                   "fetches the new images from where the store keeps them:", "", urls, ""]
    md += ["### Visible text of the changed pages", ""]
    pages = pages_section(a.base, a.head) or ["No page changed."]
    tail = ["<details><summary><code>git diff --stat</code></summary>", "", "```",
            git("diff", "--stat", a.base, a.head).rstrip(), "```", "</details>", ""]
    if a.run_url:
        tail += [f"Made by the [Update from con-site-specific]({a.run_url}) workflow; "
               "the next run replaces this branch if the store moves again.  "
               "Merge with a merge commit: squashing would lose the `datalad run` record.",
               ""]
    # Too long for a pull request's description: leave out whole pages, last
    # first, never part of one -- a cut inside a collapsed block would hide
    # the notice and leave the block open.
    text, dropped = "\n".join(md + pages + tail), 0
    while a.max_chars and len(text) > a.max_chars and pages:
        while pages and not pages[-1].startswith("<details>"):
            pages.pop()
        if pages:
            pages.pop()
            dropped += 1
        note = [f"...and {dropped} more page(s), left out for length; the full report "
                "is the run's `site-update-report` artifact.", ""]
        text = "\n".join(md + pages + note + tail)
    sys.stdout.write(text)


if __name__ == "__main__":
    main()
