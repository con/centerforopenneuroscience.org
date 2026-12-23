# SPDX-FileCopyrightText: 2026 Yaroslav Halchenko <yaroslav.o.halchenko@dartmouth.edu>
# SPDX-License-Identifier: MIT
#
# Generated with Claude Code 2.1.295 / Claude Opus 5
"""Tests for the page generators.

These exist because every defect these scripts shipped was one a test would
have caught, and none was caught by running them and looking at the output:

* a silent skip removed a person from the site with exit code 0
* a regex without `count=1` stripped every <figure> from a description,
  deleting a logo that was not the one it meant to remove
* a descending sort negated dates per character, so "2020" sorted before
  "2020-01-15"
* a path builder used the file's name instead of the person's slug, pointing
  every portrait at the same missing file
* generated markup that is not well-formed makes the table-of-contents
  extension silently drop every anchor on the page

One test per scar.
"""
import hashlib
import html
import http.server
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

import pytest
import yaml

HERE = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = HERE / "scripts"
# the store the scripts read: CON_RECORD_STORE where it is set (conrecords.py)
STORE = pathlib.Path(os.environ.get("CON_RECORD_STORE",
                                    HERE / "sourcedata/con-site-specific"))

sys.path.insert(0, str(SCRIPTS))

import render_projects  # noqa: E402 -- needs SCRIPTS on sys.path
from conrecords import RECORDS, members, one, toc_hook  # noqa: E402


def run(script, *args, store=None, expect=0):
    env = None
    if store is not None:
        env = dict(os.environ, CON_RECORD_STORE=str(store))
    p = subprocess.run([sys.executable, str(SCRIPTS / script), *args],
                       capture_output=True, text=True, env=env)
    assert p.returncode == expect, (
        f"{script} exited {p.returncode}, expected {expect}\n"
        f"stdout: {p.stdout[-2000:]}\nstderr: {p.stderr[-2000:]}")
    return p


@pytest.fixture(scope="session")
def whoweare():
    return run("render_whoweare.py").stdout


@pytest.fixture(scope="session")
def projects():
    return run("render_projects.py").stdout


@pytest.fixture
def store_copy(tmp_path):
    """A throwaway copy of the record store, for perturbation."""
    dst = tmp_path / "store"
    shutil.copytree(STORE, dst, symlinks=True,
                    ignore=shutil.ignore_patterns(".git"))
    return dst


# --- well-formedness ------------------------------------------------------

@pytest.mark.ai_generated
@pytest.mark.parametrize("page", [["render_whoweare.py"], ["render_projects.py"],
                                  ["render_objectives.py"],
                                  ["render_objectives.py", "--page"],
                                  ["render_support.py"], ["render_publications.py"]])
def test_output_is_well_formed_xml(page):
    """The ToC extension parses with strict ElementTree and, on a parse
    error, returns the page UNCHANGED -- so one malformed tag silently drops
    every anchor while the build still succeeds."""
    out = run(*page).stdout
    ET.fromstring("<root>" + out + "</root>")


@pytest.mark.ai_generated
def test_malformed_record_is_refused(store_copy):
    """An unclosed tag in a record must stop the render, not produce a page
    with no anchors."""
    f = store_copy / "metadata/records/XYZProject/datalad.yaml"
    d = yaml.safe_load(f.read_text())
    for a in d["attributes"]:
        if a["predicate"] == "dlthings:description_html":
            a["value"] = "<p>broken <strong>unclosed</p>"
    f.write_text(yaml.safe_dump(d))
    p = run("render_projects.py", store=store_copy, expect=2)
    assert "not well-formed" in p.stderr


# --- another site's graph ---------------------------------------------------

@pytest.mark.ai_generated
def test_a_project_with_a_neuroschema_id_offers_its_graph(store_copy):
    """A record carrying `neuroschema:<id>` gets a closed "NeuroSchema
    graph" naming the frame to load; a record without one gets none, and
    the page itself loads nothing from neuroschema.org.

    Asserted per project, not over the page: the store gains such ids of
    its own, and the test has to hold before and after."""
    f = store_copy / "metadata/records/XYZProject/bids.yaml"
    d = yaml.safe_load(f.read_text())
    d["identifiers"] = [{"creator": "xyzrins:projects/neuroschema",
                         "notation": "neuroschema:bids",
                         "schema_type": "dlthings:Identifier"}]
    f.write_text(yaml.safe_dump(d))
    # an identifier of another kind is not one
    f = store_copy / "metadata/records/XYZProject/datalad.yaml"
    d = yaml.safe_load(f.read_text())
    d["identifiers"] = [{"notation": "https://neuroschema.org/o/datalad/",
                         "schema_type": "dlthings:Identifier"}]
    f.write_text(yaml.safe_dump(d))
    root = ET.fromstring(run("render_projects.py", store=store_copy).stdout)

    def row(anchor):
        return next(r for r in root.iter("div") if r.get("class") == "row"
                    and r.find("h2") is not None
                    and r.find("h2").get("id") == anchor)

    assert not row("datalad").findall(".//details[@class='neuroschema']")
    # under BIDS's own heading, a direct child like its other disclosures
    folds = row("bids").findall("details[@class='neuroschema']")
    assert [x.get("data-embed-src") for x in folds] == [
        "https://neuroschema.org/ecosystem/embed/?only=bids&theme=light"]
    fold = folds[0]
    assert fold.get("open") is None
    assert fold.get("data-embed-title") == "BIDS in the NeuroSchema ecosystem graph"
    assert fold.find("summary").text == "NeuroSchema graph"
    assert fold.find("div[@class='embed-slot']") is not None
    # without JavaScript there is still a way to the graph
    assert [a.get("href") for a in fold.iter("a")] == [
        "https://neuroschema.org/ecosystem/?focus=bids"]
    # nothing fetched until one is opened
    assert not list(root.iter("iframe"))


@pytest.mark.ai_generated
def test_an_embed_is_fetched_only_when_opened_and_only_once():
    """con-embed.js: no frame, so no request to the other site, until the
    reader opens the <details>; reopening keeps the frame it made."""
    pw = pytest.importorskip("playwright.sync_api")
    src = "https://neuroschema.org/ecosystem/embed/?only=bids"
    with pw.sync_playwright() as p:
        browser = _browser(p)
        pg = browser.new_page()
        asked = []
        pg.route("https://neuroschema.org/**", lambda route: (
            asked.append(route.request.url),
            route.fulfill(content_type="text/html", body="<p>their graph</p>")))
        pg.set_content(
            f'<details data-embed-src="{src}" data-embed-title="BIDS there">'
            '<summary>NeuroSchema graph</summary>'
            '<div class="embed-slot"></div></details>')
        pg.add_script_tag(path=str(HERE / "theme/static/js/con-embed.js"))
        assert pg.locator("iframe").count() == 0 and not asked
        pg.locator("summary").click()
        pg.frame_locator("iframe").locator("p").wait_for()
        assert pg.locator("iframe").get_attribute("title") == "BIDS there"
        pg.locator("summary").click()
        pg.locator("summary").click()
        pg.wait_for_timeout(200)
        assert pg.locator("iframe").count() == 1
        assert asked == [src]
        browser.close()


# --- silent skips ---------------------------------------------------------

@pytest.mark.ai_generated
def test_missing_tier_is_reported_not_silent(store_copy):
    """Removing a person's tier used to drop them from the site, quietly."""
    f = store_copy / "metadata/records/XYZPerson/joey-hess.yaml"
    d = yaml.safe_load(f.read_text())
    d["attributes"] = [a for a in d["attributes"]
                       if a["predicate"] != "dlthings:tier"]
    f.write_text(yaml.safe_dump(d))
    out = run("render_whoweare.py", store=store_copy).stdout
    assert "Joey Hess" not in out          # genuinely absent
    # ...but a person with a tier that is simply WRONG must be reported
    d["attributes"].append({"predicate": "dlthings:tier",
                            "schema_type": "dlthings:AttributeSpecification",
                            "value": "Centroid"})   # typo: no trailing s
    f.write_text(yaml.safe_dump(d))
    p = run("render_whoweare.py", store=store_copy, expect=2)
    assert "SKIPPED joey-hess" in p.stderr


@pytest.mark.ai_generated
def test_a_person_named_only_by_given_and_family_name_renders(store_copy):
    """Records may leave out `display_label` and `formatted_name` when the
    given and family names compose the name; three new people did, and the
    render crashed on html.escape(None)."""
    f = store_copy / "metadata/records/XYZPerson/joey-hess.yaml"
    d = yaml.safe_load(f.read_text())
    d.pop("display_label", None)
    d.pop("formatted_name", None)
    d["attributes"] = [a for a in d["attributes"]
                       if a["predicate"] != "dlthings:formatted_name"]
    d["given_name"], d["family_name"] = "Joey", "Hess"
    f.write_text(yaml.safe_dump(d))
    out = run("render_whoweare.py", store=store_copy).stdout
    assert "<h3>Joey Hess</h3>" in out


@pytest.mark.ai_generated
def test_bad_section_is_reported_not_silent(store_copy):
    f = store_copy / "metadata/records/XYZProject/duecredit.yaml"
    d = yaml.safe_load(f.read_text())
    for a in d["attributes"]:
        if a["predicate"] == "dlthings:section":
            a["value"] = "software"        # lowercase typo
    f.write_text(yaml.safe_dump(d))
    p = run("render_projects.py", store=store_copy, expect=2)
    assert "SKIPPED duecredit" in p.stderr


# --- content preservation -------------------------------------------------

@pytest.mark.ai_generated
def test_second_figure_in_a_description_survives(projects):
    """EMBER's description carries a HEARTH logo in a second <figure>.  The
    renderer strips the project's own logo figure; stripping every figure
    deleted this one."""
    assert "hearth_logo.svg" in projects


@pytest.mark.ai_generated
def test_every_person_renders_a_portrait_at_its_own_path(whoweare):
    srcs = re.findall(r'src="(/theme/img/team/[^"]+)"', whoweare)
    assert len(srcs) == len(set(srcs)), "two people share a portrait path"
    assert "/theme/img/team/portrait.jpg" not in srcs


def store_records(cls):
    """(file stem, record) of every record of a class in the store."""
    return [(f.stem, yaml.safe_load(f.read_text()))
            for f in sorted((RECORDS / cls).glob("*.yaml"))]


def expected_entries(page):
    """How many headings the store asks of a page, read from the records
    themselves: a person with a `dlthings:tier`, a project, instrument or
    organization with a `dlthings:section`."""
    if page == "whoweare":
        return sum(one(d, "dlthings:tier") is not None
                   for _, d in store_records("XYZPerson"))
    return sum(one(d, "dlthings:section") is not None
               or stem in render_projects.SECTION_OVERRIDE
               for cls in ("XYZProject", "XYZInstrument", "XYZOrganization")
               for stem, d in store_records(cls))


def current_objectives():
    """The site root's objectives that have not ended."""
    root = yaml.safe_load((RECORDS / "XYZProject/site-root.yaml").read_text())
    return [i["object"] for i in root.get("influenced_by") or []
            if i["object"].startswith("xyzrins:objectives/") and not i.get("ended")]


@pytest.mark.ai_generated
@pytest.mark.parametrize("page", ["whoweare", "projects"])
def test_every_entry_the_store_asks_for_is_rendered(page):
    """A guard against silent loss: every record that asks for a heading
    gets one.  (A record that asks wrongly, with an unknown tier or
    section, fails the render instead: test_missing_tier_... and
    test_bad_section_...)"""
    out = run(f"render_{page}.py").stdout
    tag = "h3" if page == "whoweare" else "h2"
    assert len(re.findall(rf"<{tag}[^>]*>", out)) == expected_entries(page)


@pytest.mark.ai_generated
def test_section_intros_are_present(whoweare, projects):
    """Both belong to a section rather than an entity, so nothing in the
    records holds them and they were dropped the first time."""
    assert "For over a decade" in projects
    assert "push/pull relationship" in whoweare


@pytest.mark.ai_generated
def test_relation_lists_never_list_the_project_itself(projects):
    """annextube's only instrument is annextube, and "Components: annextube"
    said nothing.  A list of one is fine otherwise: hiding every such list
    also hid TR&D3 under ReproNim and OpenNeuroStudies under OpenNeuro."""
    for entry in re.split(r'<div class="row">', projects)[1:]:
        name = re.search(r"<h2[^>]*>(.*?)</h2>", entry, re.S)
        if not name:
            continue
        name = re.sub(r"<[^>]+>", "", name.group(1)).strip()
        for m in re.finditer(r'<ul class="component-list">(.*?)</ul>', entry, re.S):
            items = [re.sub(r"<[^>]+>", "", i).split(":")[0].strip()
                     for i in re.findall(r"<li>(.*?)</li>", m.group(1), re.S)]
            assert items != [name], f"{name} lists only itself"
    # a component list must gloss its entries, not just name them
    lists = re.findall(r'<ul class="component-list">(.*?)</ul>', projects, re.S)
    assert lists, "no component lists rendered"
    for body in lists:
        items = re.findall(r"<li>(.*?)</li>", body, re.S)
        glossed = [i for i in items if ":" in re.sub(r"<[^>]+>", "", i)]
        assert glossed, "a component list with no glosses at all"


@pytest.mark.ai_generated
def test_subprojects_are_listed_under_their_parent(projects):
    """A sub-project with no section of its own was invisible: EMBER's study
    template and the DICOM working groups had records and appeared nowhere."""
    i = projects.index(">DICOM</h2>")
    block = projects[i:i + 4000]
    assert "DICOM WG-16" in block and "DICOM WG-32" in block
    assert "study-template" in projects


@pytest.mark.ai_generated
def test_subprojects_follow_their_parent(projects):
    """Sorting a section by date alone scattered a family: BIDS's four
    sub-projects landed in three different places and DICOM came after both
    its working groups."""
    i = projects.index(">Standards</h1>")
    j = projects.find("<h1", i + 1)
    names = [re.sub(r"<[^>]+>", "", m).strip()
             for m in re.findall(r"<h2[^>]*>(.*?)</h2>", projects[i:j], re.S)]
    bids = names.index("Brain Imaging Data Structure (BIDS)")
    for kid in ("BEP020", "BEP028", "BEP032", "BEP044", "BIDS 2.0"):
        assert names.index(kid) > bids, f"{kid} should follow BIDS"
    dicom = names.index("DICOM")
    for kid in ("DICOM WG-16", "DICOM WG-32"):
        assert names.index(kid) > dicom, f"{kid} should follow DICOM"
    # and contiguously -- nothing unrelated wedged between a parent and its
    # children.  However many there are: the store adds BEPs (047 and 036
    # arrived with one update), and a count written here failed that update.
    family = [n for n in names if re.fullmatch(r"BEP\d+|BIDS 2\.0", n)]
    assert len(family) >= 5
    assert set(names[bids + 1:bids + 1 + len(family)]) == set(family)


@pytest.mark.ai_generated
def test_one_list_per_project_not_two(projects):
    """`part_of` and `generated_by` are two slots in the records but one
    question for a reader -- what is inside this project.  Rendering them as
    "Components:" and "Within it:" meant BIDS's four BEPs looked like a
    different kind of thing from DataLad's extensions, for no reason visible
    on the page."""
    assert "Within it" not in projects
    assert 'class="subprojects"' not in projects
    m = re.search(r"<h2[^>]*>Brain Imaging Data Structure \(BIDS\)</h2>"
                  r"(.*?)(?=<h2 )", projects, re.S)
    body = m.group(1)
    assert body.count('<ul class="component-list">') == 1
    listed = re.findall(r'<li><a href="([^"]+)"[^>]*>(.*?)</a>',
                        body.split("component-list")[-1])
    names = {n for _, n in listed}
    assert {"BEP028", "BEP032", "BEP044", "BIDS 2.0"} <= names, names
    # and each links to its own entry on this page, not off-site
    for href, name in listed:
        if name in ("BEP028", "BEP032", "BEP044", "BIDS 2.0"):
            assert href.startswith("#"), f"{name} leaves the page: {href}"


@pytest.mark.ai_generated
def test_a_gloss_is_not_also_a_tooltip(projects):
    """The tooltip repeated the gloss printed beside it, word for word: a
    second copy of every description in the HTML and in the accessibility
    tree."""
    for body in re.findall(r'<ul class="component-list">(.*?)</ul>',
                           projects, re.S):
        for item in re.findall(r"<li>(.*?)</li>", body, re.S):
            tip = re.search(r'title="([^"]*)"', item)
            text = re.sub(r"<[^>]+>", "", item)
            if tip and ":" in text:
                assert tip.group(1) not in text, \
                    "tooltip duplicates the visible gloss"


@pytest.mark.ai_generated
def test_components_and_collaborations_are_one_kind_of_list(projects):
    """EMBER and ReproNim had a bare "Components:" heading where DataLad and
    DANDI had a disclosure; DANDI's description listed dandisets and DANDI
    Compute by hand; OpenNeuro and DataLad read as ReproNim's components
    though they are only run with it."""
    assert "<strong>Components:</strong>" not in projects

    def entry(pid):
        e = projects[projects.index(f'id="{pid}"'):]
        return e[:e.index('<div class="row">')]

    def listed(e, summary):
        block = e[e.index(f"{summary}</summary>"):]
        block = block[:block.index("</ul>")]
        return [re.sub(r"<[^>]+>", "", i).split(":")[0].strip()
                for i in re.findall(r"<li>(.*?)</li>", block, re.S)]

    dandi = entry("dandi")
    comps = listed(dandi, re.search(r"<summary>(\d+ components?)", dandi).group(1))
    assert {"dandisets", "DANDI Compute", "backups2datalad"} <= set(comps)
    assert "<ul> <li>" not in dandi           # no hand-kept list left above them
    repronim = entry("repronim")
    assert listed(repronim, "2 collaborative projects") == ["DataLad", "OpenNeuro"]
    assert "DataLad" not in listed(repronim, re.search(
        r"<summary>(\d+ components?)", repronim).group(1))
    openneuro = entry("openneuro")
    assert "OpenNeuroStudies" in listed(openneuro, re.search(
        r"<summary>(\d+ components?)", openneuro).group(1))


# --- ordering -------------------------------------------------------------

@pytest.mark.ai_generated
def test_dates_sort_descending_even_when_one_prefixes_another():
    """A key that negated each character compared elementwise, so "2020"
    sorted before "2020-01-15"."""
    rows = [{"slug": s, "started": d, "section": "Software", "d": {}}
            for s, d in [("a", "2020"), ("b", "2020-01-15"), ("c", "2021"),
                         ("d", "2019-12"), ("e", None)]]
    # the renderer's own sort, not a copy of it in the test
    assert [r["slug"] for r in render_projects.by_recency(rows)] \
        == ["c", "b", "a", "d", "e"]
    # flagships jump the queue whatever their date
    rows.append({"slug": "pymvpa", "started": "2008", "section": "Software",
                 "d": {}})
    assert render_projects.by_recency(rows)[0]["slug"] == "pymvpa"


@pytest.mark.ai_generated
def test_emeritus_sorts_by_departure_and_others_by_arrival(whoweare):
    def tier_block(name):
        i = whoweare.index(f"<h2>{name}</h2>")
        j = whoweare.find("<h2>", i + 1)
        return whoweare[i:j if j > 0 else len(whoweare)]
    # the founding director leads the Centroids despite having no date
    assert tier_block("Centroids").index("Yaroslav") < \
        tier_block("Centroids").index("Austin")
    # Hanke leads Collaborators -- CON's founding, earliest of that tier
    assert tier_block("Collaborators").index("Michael Hanke") < \
        tier_block("Collaborators").index("Adina Wagner")



@pytest.mark.ai_generated
def test_past_people_close_the_page(whoweare):
    """Former people come after every logo strip, and those who worked with
    CON rather than within it have a tier of their own."""
    assert re.findall(r"<h2>([^<]*)</h2>", whoweare) == [
        "Centroids", "Collaborators", "Affiliated Faculty",
        "Collaborating labs &amp; groups", "Partners",
        "Collaborating projects", "Emeritus", "Emeritus Collaborators"]
    past = whoweare[whoweare.index("<h2>Emeritus Collaborators</h2>"):]
    assert "<h3>Mike Grauer</h3>" in past
    assert "<h3>John Wodder</h3>" not in past

# --- navigation ---------------------------------------------------------

def _build(tmp):
    """Build the site and return the built pages."""
    out = tmp / "site"
    r = subprocess.run([sys.executable, "-m", "pelican", "content", "-o", str(out),
                        "-s", "pelicanconf.py"], cwd=HERE, capture_output=True,
                       text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    return out


@pytest.fixture(scope="module")
def served_site(tmp_path_factory):
    """The built site over HTTP, as the browser tests see it.

    Threaded, because a browser fetches scripts and images concurrently and
    a serial server reset queued connections -- a missing plugin then looked
    like a site bug.  The links are extensionless (`/projects`), as in
    production, so a request without a suffix is answered from `<path>.html`
    the way `pelican.server` (`make serve`) does.
    """
    out = _build(tmp_path_factory.mktemp("served"))

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(out), **kw)

        def send_head(self):
            path = self.path.split("?", 1)[0].split("#", 1)[0]
            if (path != "/" and not path.endswith("/")
                    and not (out / path.lstrip("/")).exists()
                    and (out / (path.lstrip("/") + ".html")).is_file()):
                self.path = path + ".html"
            return super().send_head()

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()


def _browser(pw):
    """Chromium, or a skip where there is none -- except where CI says one
    must be there, since a skipped browser test is a green check that
    tested nothing."""
    try:
        return pw.chromium.launch()
    except Exception as exc:                               # no browser installed
        if os.environ.get("CON_REQUIRE_BROWSER"):
            raise
        pytest.skip(f"chromium unavailable: {exc}")


@pytest.mark.ai_generated
def test_sidebar_nests_sections_inside_their_own_item(tmp_path):
    """Each section's <ul> must be a CHILD of that section's <li>.

    The CSS that reveals a section's entries is
    `.bs-docs-sidebar .nav > .active > ul`, so a <ul> that is merely a
    SIBLING of the <li> never shows -- which is what shipped: clicking
    Archives highlighted it and revealed nothing.

    An earlier version of this test counted <ul> nesting depth over the raw
    string, and a sibling <ul> increments that too, so it passed on the
    broken markup.  This one walks parents.
    """
    out = _build(tmp_path)
    for name, want in (("projects", 7), ("whoweare", 8)):
        t = (out / f"{name}.html").read_text()
        i = t.index('id="full-toc"')
        j = t.index("</div>", i)

        class P(HTMLParser):
            def __init__(s):
                super().__init__()
                s.stack = []          # open elements
                s.sections = []       # (text, has_child_ul)
                s.cur = None
                s.bad = []
            def handle_starttag(s, tag, attrs):
                if tag in ("ul", "li"):
                    if tag == "ul" and s.stack and s.stack[-1][0] == "ul":
                        s.bad.append("ul directly inside ul")
                    # a <ul> whose parent is an <li> is that item's children
                    if tag == "ul" and len(s.stack) == 2 and s.stack[-1][0] == "li":
                        s.sections[-1] = (s.sections[-1][0], True)
                    s.stack.append((tag, len(s.stack)))
                elif tag == "a" and dict(attrs).get("href", "").startswith("#"):
                    s.cur = len(s.stack)
            def handle_data(s, d):
                if s.cur is not None and d.strip():
                    if s.cur == 2:    # ul > li > a  == a top-level section
                        s.sections.append((d.strip(), False))
                    s.cur = None
            def handle_endtag(s, tag):
                if tag in ("ul", "li"):
                    if s.stack and s.stack[-1][0] == tag:
                        s.stack.pop()
                    else:
                        s.bad.append(f"mismatched </{tag}>")

        p = P()
        p.feed(t[t.index("<ul", i):j])
        assert not p.bad, f"{name}: malformed sidebar: {p.bad}"
        assert len(p.sections) == want, \
            f"{name}: {len(p.sections)} sections, expected {want}: {p.sections}"
        childless = [s for s, has in p.sections if not has]
        # the three logo strips on whoweare genuinely have no sub-entries
        allowed = {"Collaborating projects", "Collaborating labs & groups",
                   "Partners"}
        assert not (set(childless) - allowed), \
            f"{name}: sections with no nested list of their own: {childless}"


@pytest.mark.ai_generated
def test_cross_page_links_land_on_a_real_heading(tmp_path):
    """whoweare's "Related projects" links INTO the projects page, so the
    anchors have to be the ones the ToC extension will actually produce
    there -- a different page's ids, which the same-page check above cannot
    see."""
    out = _build(tmp_path)
    ids = set(re.findall(r'id="([^"]+)"',
                         (out / "projects.html").read_text()))
    who = (out / "whoweare.html").read_text()
    links = set(re.findall(r'href="/projects#([^"]+)"', who))
    assert links, "whoweare links to no project at all"
    assert not links - ids, f"dead cross-page anchors: {sorted(links - ids)}"


@pytest.mark.ai_generated
def test_people_links_land_on_a_real_whoweare_heading(tmp_path):
    """The reverse direction: a project's "N people" list links INTO
    whoweare, built from the person's name the same way whoweare's heading
    is, so a mismatch is a dead link the same-page check cannot see."""
    out = _build(tmp_path)
    ids = set(re.findall(r'id="([^"]+)"',
                         (out / "whoweare.html").read_text()))
    links = set(re.findall(r'href="/whoweare#([^"]+)"',
                           (out / "projects.html").read_text()))
    assert len(links) > 20, f"projects links to only {len(links)} people"
    assert not links - ids, f"dead cross-page anchors: {sorted(links - ids)}"


@pytest.mark.ai_generated
def test_project_people_include_their_components_people(projects):
    """DANDI's own record names three people; its components name the rest
    of the team.  A role held only through a component says which one, and
    a sub-project's people stay with the sub-project: STAMPED is `part_of`
    DANDI, and John Lee's only link to DANDI is through STAMPED."""
    i = projects.index('class="people"', projects.index('<h2 id="dandi">'))
    block = projects[i:projects.index("</details>", i)]
    assert "Cody Baker</a>" in block and "Isaac To</a>" in block
    assert re.search(r"Isaac To</a> &#8212; [^<]*<small>\(dandi-schema", block)
    assert "John Lee</a>" not in block
    for item in re.findall(r"<li>(.*?)</li>", block, re.S):
        assert "&#8212;" in item, f"person with no role: {item}"


@pytest.mark.ai_generated
def test_a_person_who_leads_a_group_says_so(whoweare):
    """The fact lives on the ORGANIZATION record -- `influenced_by` plus a
    lead role -- so nothing in the person's own record shows it, and the
    page said nothing for years."""
    def block(name):
        i = whoweare.index(f"<h3>{name}</h3>")
        j = whoweare.find("<h3>", i + 1)
        return whoweare[i:j if j > 0 else len(whoweare)]
    for who, group in (("Michael Hanke", "Psychoinformatics"),
                       ("Jean-Baptiste Poline", "ORIGAMI Lab"),
                       ("James V. Haxby", "Haxby Lab")):
        b = block(who)
        assert 'class="col-md-9 col-sm-9 leads"' in b, f"{who}: no Leads line"
        assert group in b.split('class="col-md-9 col-sm-9 leads"')[1][:300], \
            f"{who} should be shown leading {group}"


@pytest.mark.ai_generated
def test_related_projects_are_linked_and_roled(whoweare):
    """A "Related projects" entry with no link is a dead end, and one with
    no role does not say why the person is in the list.  Restricting the
    list to projects with a heading on /projects dropped Joey Hess's only
    entry (git-annex is a collaborating project), so off-page links are
    expected and must be real URLs."""
    bodies = re.findall(r'<ul class="related-list">(.*?)</ul>', whoweare, re.S)
    assert len(bodies) > 5, f"only {len(bodies)} people have a related list"
    seen_offpage, linked, bare = False, 0, 0
    for body in bodies:
        for item in re.findall(r"<li>(.*?)</li>", body, re.S):
            assert "&#8212;" in item, f"related entry with no role: {item}"
            href = re.search(r'href="([^"]*)"', item)
            if not href:
                # HRF models and Hyperalignment infrastructure are advisory
                # efforts with no site and no heading of their own; naming
                # them unlinked beats inventing a destination
                bare += 1
                continue
            linked += 1
            assert href.group(1) != "#", f"placeholder link: {item}"
            seen_offpage |= href.group(1).startswith("http")
    assert seen_offpage, "no off-page project link survived"
    assert linked > 10 * bare, f"{bare} of {linked + bare} entries go nowhere"


@pytest.mark.ai_generated
def test_the_collaborating_strip_holds_no_sub_projects(whoweare):
    """A BEP is `part_of: bids` rather than `part_of: xyzrins:.`, so testing
    only for the latter put the four BEPs, the two DICOM working groups and
    ember's study-template in the strip as independent collaborations --
    next to the parent they belong to."""
    i = whoweare.index('id="collaborating-projects"')
    j = whoweare.index("<h2>", i)
    strip = whoweare[i:j]
    for name in ("BEP028", "BEP032", "BEP044", "BIDS 2.0",
                 "DICOM WG-16", "DICOM WG-32", "study-template", "TR&amp;D3"):
        assert f'title="{name}"' not in strip, f"{name} is not a collaboration"
    # and the parents it does hold are still there
    for name in ("BIDS", "DICOM", "git-annex"):
        assert f'title="{name}"' in strip, f"{name} went missing"


def test_no_broken_in_page_links(tmp_path):
    """A component linking to a sibling entry must land on it.  The ToC
    extension rewrites every id to a hook derived from the heading text, so
    an anchor built from a record slug does not survive the build."""
    out = _build(tmp_path)
    for name in ("projects", "whoweare"):
        t = (out / f"{name}.html").read_text()
        ids = set(re.findall(r'id="([^"]+)"', t))
        links = {a for a in re.findall(r'href="#([^"]+)"', t) if a}
        assert not links - ids, f"{name}: broken anchors {sorted(links - ids)}"


# --- assets ---------------------------------------------------------------

@pytest.mark.ai_generated
@pytest.mark.parametrize("page", ["render_whoweare.py", "render_projects.py"])
def test_every_image_resolves_on_disk(page):
    out = run(page).stdout
    missing = [s for s in set(re.findall(r'src="(/theme/[^"]+)"', out))
               if not (HERE / "theme/static" / s.replace("/theme/", "", 1)).exists()]
    assert not missing, f"{page} references images that do not exist: {missing}"


@pytest.mark.ai_generated
def test_every_section_expands_when_clicked(served_site):
    """Clicking a section in the sidebar must make it current AND reveal its
    entries -- in a browser, which is the only place this is decidable.

    Three separate things conspired to break this, none visible in the
    markup: the bs-docs sidebar reveals a section only while its <li> has
    `.active`, which scrollspy moves; a 70px `scroll-margin-top` left the
    jump 0.4px short of the section's own scrollspy offset, so the PREVIOUS
    section stayed open; and the page could not scroll far enough for the
    last two sections to ever become current.
    """
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        browser = _browser(p)
        pg = browser.new_page(viewport={"width": 1500, "height": 1000})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        for page in ("projects", "whoweare"):
            pg.goto(f"{served_site}/{page}.html")
            pg.wait_for_timeout(1200)
            # only sections that HAVE entries can show any; whoweare's
            # "Collaborating projects" is a leaf
            names = pg.eval_on_selector_all(
                "#full-toc > ul > li:has(> ul) > a",
                "els => els.map(e => e.textContent)")
            assert len(names) > 3, f"{page}: only {names} in the sidebar"
            for name in names:
                pg.eval_on_selector(
                    f"#full-toc a:text-is({name!r})", "el => el.click()")
                # wait for the condition, not for a fixed 600ms: four
                # browser launches in one run made that too short under
                # load and the test failed in the suite while passing
                # alone
                try:
                    pg.wait_for_function(
                        "n => [...document.querySelectorAll("
                        "'#full-toc li.active > a')].some("
                        "a => a.textContent === n)", arg=name, timeout=5000)
                except Exception:
                    pass            # let the assertion below report it
                active = pg.eval_on_selector_all(
                    "#full-toc li.active > a", "els => els.map(e => e.textContent)")
                shown = pg.eval_on_selector_all(
                    "#full-toc li.active > ul.nav:visible li > a",
                    "els => els.map(e => e.textContent)")
                assert name in active, \
                    f"{page}: clicking {name!r} made {active} current"
                assert shown, f"{page}: {name!r} is current but shows no entries"
        assert not errors, errors
        browser.close()


@pytest.mark.ai_generated
def test_menu_sidebar_entries_and_cross_page_links_in_a_browser(served_site):
    """The rest of the navigation a reader uses, in a browser.

    * every top-menu page loads from the extensionless link the menu holds;
    * every ENTRY under a sidebar section, not just the sections, becomes
      current when clicked and brings its heading into view below the fixed
      navbar -- the projects and people the sidebar exists to reach;
    * a link from one page into the other lands on its heading: the NWB
      relabel left five such links pointing at an anchor that no longer
      existed, which only a cross-page check notices;
    * nothing on any of these pages fails to load or throws.
    """
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        browser = _browser(p)
        pg = browser.new_page(viewport={"width": 1500, "height": 1000})
        errors, failed = [], []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("response", lambda r: r.url.startswith(served_site)
              and r.status >= 400 and failed.append((r.status, r.url)))

        pg.goto(f"{served_site}/index.html")
        menu = pg.eval_on_selector_all(
            ".navbar-collapse a[href^='/']",
            "els => els.map(e => [e.textContent.trim(), e.getAttribute('href')])")
        assert [t for t, _ in menu] == ["Who we are", "Projects", "Engage",
                                        "Support", "Publications", "Explore"], menu
        for text, href in menu:
            pg.goto(f"{served_site}/index.html")
            with pg.expect_navigation():
                pg.click(f".navbar-collapse a[href='{href}']")
            assert pg.title() == text, f"menu {text!r} opened {pg.title()!r}"

        for page in ("projects", "whoweare"):
            pg.goto(f"{served_site}/{page}.html")
            entries = pg.eval_on_selector_all(
                "#full-toc > ul > li > ul > li > a",
                "els => els.map(e => e.getAttribute('href'))")
            assert len(entries) > 20, f"{page}: only {len(entries)} entries"
            # Wait for the END STATE -- current, and its heading below the
            # 50px navbar rather than further down -- not for `.active`
            # alone: the previous click's scroll can leave this entry active
            # already, and sampling then measured the heading before this
            # click's jump and the theme's navbar correction had run.
            settled = (
                "h => { const a = document.querySelector("
                "`#full-toc li.active > ul > li.active > a[href='${h}']`);"
                " const r = document.getElementById(h.slice(1))"
                "?.getBoundingClientRect();"
                " return !!a && !!r && r.top >= 0 && r.top < 200 }")
            failed_entries = []
            for href in entries:
                pg.eval_on_selector(f"#full-toc a[href='{href}']",
                                    "el => el.click()")
                try:
                    pg.wait_for_function(settled, arg=href, timeout=5000)
                except Exception:
                    state = pg.evaluate(
                        "h => [!!document.querySelector("
                        "`#full-toc li.active > ul > li.active > a[href='${h}']`),"
                        " document.getElementById(h.slice(1))"
                        "?.getBoundingClientRect().top]", href)
                    failed_entries.append(
                        (href, "current" if state[0] else "not current",
                         f"heading at {state[1]}px"))
                    if len(failed_entries) == 3:
                        break       # broken for all, most likely; fail fast
            assert not failed_entries, (
                f"{page}: entries that did not become current with their "
                f"heading in view: {failed_entries}")

        for src, dst in (("whoweare", "projects"), ("projects", "whoweare")):
            pg.goto(f"{served_site}/{src}.html")
            links = pg.eval_on_selector_all(
                f"a[href^='/{dst}#']", "els => els.map(e => e.getAttribute('href'))")
            assert links, f"{src} links to no {dst} entry"
            # the first, and NWB's: the one a relabel broke
            for link in dict.fromkeys(
                    [links[0]] + [h for h in links if h == "/projects#nwb_"]):
                pg.goto(f"{served_site}/{src}.html")
                with pg.expect_navigation():
                    pg.eval_on_selector(f"a[href='{link}']", "el => el.click()")
                anchor = link.split("#", 1)[1]
                pg.wait_for_function(
                    "a => { const r = document.getElementById(a)"
                    "?.getBoundingClientRect(); return r && r.top >= 0 && r.top < 200 }",
                    arg=anchor, timeout=5000)

        assert not failed, f"requests that failed: {failed[:10]}"
        assert not errors, errors
        browser.close()


@pytest.mark.ai_generated
def test_two_quick_sidebar_clicks_land_on_the_second(served_site):
    """The theme's sidebar handler scrolled back 65px from wherever the page
    was, 10ms after a click.  A second click inside those 10ms -- or one on
    a machine busy enough to run the timer late, which is how CI found it --
    took the 65px off twice: the heading landed at 130px, past scrollspy's
    70px offset, and the PREVIOUS entry stayed highlighted.  Two clicks in
    one task reproduce it every time."""
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        browser = _browser(p)
        pg = browser.new_page(viewport={"width": 1500, "height": 1000})
        for page in ("whoweare", "projects"):
            pg.goto(f"{served_site}/{page}.html")
            second = pg.evaluate(
                "() => { const a = document.querySelectorAll("
                "'#full-toc > ul > li > ul > li > a');"
                " a[1].click(); a[2].click(); return a[2].getAttribute('href') }")
            pg.wait_for_timeout(300)        # well past the vendor's 10ms timer
            top = pg.evaluate(
                "h => document.getElementById(h.slice(1))"
                ".getBoundingClientRect().top", second)
            current = pg.eval_on_selector_all(
                "#full-toc li.active > ul > li.active > a",
                "els => els.map(e => e.getAttribute('href'))")
            assert 50 <= top < 70, f"{page}: {second} landed at {top}px"
            assert current == [second], f"{page}: {current} current, not {second}"
        browser.close()


@pytest.mark.ai_generated
def test_top_menu_order(tmp_path):
    """Engage sat before Projects because the two pages shared
    `order: 3` and the menu sort is stable -- so the order was decided by
    which filename Pelican happened to read first, not by anything anyone
    wrote. Distinct numbers, and a test that says what they are for."""
    out = _build(tmp_path)
    t = (out / "projects.html").read_text()
    # the menu itself, not the toggle button that targets it, which sits
    # before the brand
    i = t.index('id="navbar-collapse"')
    j = t.index("</ul>", i)
    # tags stripped: the off-site items end in icon <span>s
    menu = [re.sub(r"<[^>]+>", "", m).strip() for m in
            re.findall(r"<a [^>]*>(.*?)</a>", t[i:j], re.S)]
    assert menu == ["Who we are", "Projects", "Engage", "Support",
                    "Publications", "Explore", "Hub", "CONTube",
                    "Search"], menu


@pytest.mark.ai_generated
def test_no_escaped_entities_in_plain_text_fields(whoweare, projects):
    """A record value that is NOT description_html is plain text, and the
    renderer escapes what it is given -- so an `&amp;` left in one by the
    extraction printed literally.  Vadim Melnik had two position attributes
    saying the same thing, one of them escaped, and the page showed both."""
    for page in (whoweare, projects):
        for m in re.finditer(r'class="[^"]*position[^"]*">(.*?)</div>', page):
            assert "&amp;amp;" not in m.group(1), m.group(1)
    # and the duplicate itself
    assert whoweare.count("Software Engineer &amp; Consultant") == 1


@pytest.mark.ai_generated
def test_phone_is_readable_and_still_dialable(whoweare):
    """`tel:` URIs allow only `-` and `.` as visual separators (RFC 3966),
    so the canonical value is `tel:+1(603)6469834` -- stripping the scheme
    for the label gave "+1(603)6469834" where the page had always shown
    the spaced form."""
    m = re.search(r'<a href="(tel:[^"]+)" class="phone">([^<]+)</a>', whoweare)
    assert m, "no phone link"
    assert m.group(2) == "+1 (603) 646-9834", m.group(2)
    assert "(" in m.group(1)          # href is still the canonical URI


@pytest.mark.ai_generated
def test_no_links_to_services_that_closed(whoweare):
    """Google+ shut down in April 2019 and two entries still linked to it.
    The records keep the account -- it was true -- but the page should not
    hand a reader a dead link."""
    assert "plus.google.com" not in whoweare
    assert "googleplus" not in whoweare


@pytest.mark.ai_generated
def test_every_icon_class_has_a_rule(whoweare, projects):
    """`.contact a` sets a DEFAULT background-image -- the Twitter bird --
    so a class with no rule of its own does not render as nothing, it
    renders as Twitter.  Three classes shipped that way once."""
    css = (HERE / "theme/static/css/site.css").read_text()
    for page, name in ((whoweare, "whoweare"), (projects, "projects")):
        for block in re.findall(r'<(?:div|span) class="[^"]*contact[^"]*">(.*?)'
                                r'</(?:div|span)>', page, re.S):
            for cls in re.findall(r'<a [^>]*class="([a-z0-9-]+)"', block):
                assert f".contact .{cls} {{" in css, \
                    f"{name}: .{cls} has no icon rule, so it renders as Twitter"


@pytest.mark.ai_generated
def test_project_links_are_icons_not_words(projects):
    """The metadata strip said "Home page" and "Source" in words while the
    person pages next to it used icons for the same links."""
    metas = re.findall(r'<p class="project-meta"><small>(.*?)</small>', projects)
    assert len(metas) > 30, f"only {len(metas)} metadata strips"
    linked = [m for m in metas if "<a " in m]
    assert len(linked) == len(metas), "a project with no link at all"
    for m in linked:
        assert 'class="contact"' in m, f"links not rendered as icons: {m[:90]}"
        # the label survives for a screen reader, and as a tooltip
        for a in re.findall(r"<a [^>]*>(.*?)</a>", m):
            assert a.strip(), "an icon with no accessible label"
        assert m.count("title=") == m.count("<a ")


@pytest.mark.ai_generated
def test_no_role_renders_as_a_bare_pid(whoweare):
    """Role labels come from the XYZAgentRole records and fall back to the
    pid, so a role used in an association but never defined prints as
    "Haxby 2001 -- marcrel:dtm"."""
    for body in re.findall(r'<ul class="related-list">(.*?)</ul>', whoweare, re.S):
        for item in re.findall(r"<li>(.*?)</li>", body, re.S):
            text = re.sub(r"<[^>]+>", "", item)
            assert not re.search(r"\b(marcrel|obo|xyzrins):", text), text.strip()


# --- the front page's objectives ------------------------------------------

def _site_root(store):
    return store / "metadata/records/XYZProject/site-root.yaml"


@pytest.mark.ai_generated
def test_objectives_follow_the_site_root():
    """Every current objective of the site root, in the record's order."""
    root = yaml.safe_load(_site_root(STORE).read_text())
    titles = {}
    for f in (STORE / "metadata/records/XYZObjective").glob("*.yaml"):
        d = yaml.safe_load(f.read_text())
        titles[d["pid"]] = d["title"]
    want = [html.escape(titles[i["object"]]) for i in root["influenced_by"]
            if i["object"].startswith("xyzrins:objectives/") and not i.get("ended")]
    out = run("render_objectives.py").stdout
    assert re.findall(r"<span>(.*?)</span>", out) == want


@pytest.mark.ai_generated
def test_an_ended_objective_is_left_out(store_copy):
    f = _site_root(store_copy)
    d = yaml.safe_load(f.read_text())
    gone = d["influenced_by"][0]
    gone["ended"] = {"at_time": "2026-01-01", "schema_type": "dlthings:End"}
    f.write_text(yaml.safe_dump(d))
    out = run("render_objectives.py", store=store_copy).stdout
    assert "Promote open science" not in out


@pytest.mark.ai_generated
def test_a_missing_objective_is_reported_not_silent(store_copy):
    f = _site_root(store_copy)
    d = yaml.safe_load(f.read_text())
    d["influenced_by"][0]["object"] = "xyzrins:objectives/no-such-thing"
    f.write_text(yaml.safe_dump(d))
    p = run("render_objectives.py", store=store_copy, expect=2)
    assert "no-such-thing" in p.stderr


@pytest.mark.ai_generated
def test_objective_paragraphs_take_the_principles_layout():
    """First paragraph plain, the rest as the pitch; Markdown links become
    links rather than brackets on the page."""
    out = run("render_objectives.py").stdout
    cell = out[out.index("Understand brain function"):]
    assert re.search(r"<p>We are developing ways.*?</p>\s*<p class=\"pitch\">Films",
                     cell, re.S)
    assert '<a href="https://www.psychoinformatics.de/objectives/' in cell
    assert "](http" not in out


@pytest.mark.ai_generated
def test_a_short_last_row_is_centred():
    """Seven objectives leave one in the last row of three."""
    rows = run("render_objectives.py").stdout.split('<div class="row">')[1:]
    assert "col-md-offset-4" in rows[-1]
    assert not any("offset" in r for r in rows[:-1])


@pytest.mark.ai_generated
def test_front_page_carries_the_objectives(tmp_path):
    page = (_build(tmp_path) / "index.html").read_text()
    assert page.index("<h1>Our principles</h1>") < page.index("<h1>Objectives</h1>") \
        < page.index("Preserve research artifacts") < page.index("View our projects")


@pytest.mark.ai_generated
def test_objectives_page_lists_the_projects_of_each():
    """Each objective is a heading, and a project appears under every
    objective its record names -- DataLad under both of its own."""
    out = run("render_objectives.py", "--page").stdout
    heads = re.findall(r"<h2>(.*?)</h2>", out)
    assert len(heads) == len(current_objectives())
    sections = dict(zip(heads, re.split(r"<h2>.*?</h2>", out)[1:]))
    datalad = '<span>DataLad</span>'
    assert datalad in sections["Build tools for reproducible, shareable science"]
    assert datalad in sections["Preserve research artifacts"]
    assert datalad not in sections["Connect tools, standards, and communities"]


@pytest.mark.ai_generated
def test_front_page_objectives_lead_to_their_section():
    """Each card's heading links to the hook the ToC extension will give
    that objective's heading on the objectives page."""
    cards = run("render_objectives.py").stdout
    page = run("render_objectives.py", "--page").stdout
    hooks = {toc_hook(html.unescape(h)) for h in re.findall(r"<h2>(.*?)</h2>", page)}
    links = re.findall(r'href="/objectives#([^"]+)"', cards)
    assert len(links) == len(current_objectives())
    assert set(links) == hooks


@pytest.mark.ai_generated
def test_a_project_without_a_page_links_to_its_grant():
    """HRF models has no projects-page entry and no site of its own; its
    tile leads to the grant funding it, with its description as tooltip."""
    out = run("render_objectives.py", "--page").stdout
    tile = re.search(r'<li><a href="([^"]+)" title="([^"]+)"><span>HRF models</span>', out)
    assert tile
    assert tile.group(1) == "https://reporter.nih.gov/project-details/10585582"
    assert "advisory" in tile.group(2)


@pytest.mark.ai_generated
def test_support_lists_every_grant_under_its_funder():
    out = run("render_support.py").stdout
    # CON's own: a grant that names a member, as PI or otherwise.  The BMBF
    # awards to Michael Hanke fund DataLad, not the center.
    ours = members() | {"ror:04tfhh831"}
    grants = [f for f in (STORE / "metadata/records/XYZGrant").glob("*.yaml")
              if any(a["object"] in ours and "marcrel:fnd" not in (a.get("roles") or [])
                     for a in yaml.safe_load(f.read_text()).get("attributed_to") or [])]
    assert len(grants) >= 11
    # one per grant, and CCN's hosting in the same markup
    assert out.count('<span class="grant-title">') == len(grants) + 1
    nsf = out[out.index("organizations/nsf/logo"):]
    assert "showAward?AWD_ID=1429999" in nsf
    assert "reporter.nih.gov/project-details/8999833" in out
    # instruments name their funding as projects do, and are listed too
    repronim = next(li for li in out.split("<li>") if "2P41EB019936" in li)
    assert "datalad-container" in repronim and "ReproIn" in repronim
    # the CCN block is section copy, not a record, and must survive
    assert "ccn-logo" in out
    # every funder heading names the funder, logo or not
    heads = re.findall(r'<h2[^>]*>.*?</h2>', out)
    assert all("<span>" in h and ("<img" in h or "no-logo" in h) for h in heads)
    assert any("National Institutes of Health" in h for h in heads)


@pytest.mark.ai_generated
def test_a_grant_without_a_known_funder_is_reported_not_silent(store_copy):
    f = store_copy / "metadata/records/XYZGrant/nsf-1429999.yaml"
    d = yaml.safe_load(f.read_text())
    d["attributed_to"][0]["object"] = "ror:000000000"
    f.write_text(yaml.safe_dump(d))
    p = run("render_support.py", store=store_copy, expect=2)
    assert "nsf-1429999" in p.stderr


@pytest.mark.ai_generated
def test_a_funder_new_to_the_page_is_listed_not_fatal(store_copy):
    """A grant from a funder whose record does not say what it is (NITRC has
    no dcterms:type) must not stop the build: the daily store update failed
    on BMBF and The Neuro when the sections were a table in the script."""
    org = store_copy / "metadata/records/XYZOrganization/nitrc.yaml"
    pid = yaml.safe_load(org.read_text())["pid"]
    f = store_copy / "metadata/records/XYZGrant/nsf-1429999.yaml"
    d = yaml.safe_load(f.read_text())
    d["attributed_to"][0]["object"] = pid
    f.write_text(yaml.safe_dump(d))
    p = run("render_support.py", store=store_copy)
    assert pid in p.stderr and "Other" in p.stderr
    assert "::warning" not in p.stderr
    p = subprocess.run([sys.executable, str(SCRIPTS / "render_support.py")],
                       capture_output=True, text=True,
                       env=dict(os.environ, CON_RECORD_STORE=str(store_copy),
                                GITHUB_ACTIONS="true"))
    assert p.returncode == 0 and f"::warning::funder {pid}" in p.stderr
    other = p.stdout[p.stdout.index("<h1>Other</h1>"):]
    assert "NITRC" in other and "DataGit" in other
    assert re.findall(r"<h1>(.*?)</h1>", p.stdout)[-1] == "Other"


@pytest.mark.ai_generated
def test_a_funders_section_and_logo_come_from_the_store(store_copy):
    """The section is read from the organization's dcterms:type and the logo
    from the store's content/organizations/<record>/, neither from a table."""
    nsf_logos = store_copy / "content/organizations/nsf"
    for f in nsf_logos.glob("logo.*"):
        f.unlink()
    out = run("render_support.py", store=store_copy).stdout
    federal = out[out.index("<h1>Federal</h1>"):out.index("<h1>Corporate</h1>")]
    assert re.search(r'<img src="/theme/img/organizations/nih/logo\.\w+" alt="" />',
                     federal)
    # without a logo in the store the slot stays, empty
    nsf = federal[federal.index("https://www.nsf.gov"):]
    assert nsf.index('class="no-logo"') < nsf.index("National Science Foundation")

    f = store_copy / "metadata/records/XYZOrganization/nsf.yaml"
    d = yaml.safe_load(f.read_text())
    for a in d["attributes"]:
        if a["predicate"] == "dcterms:type" and a["value"] == "government":
            a["value"] = "company"
    f.write_text(yaml.safe_dump(d))
    logo = nsf_logos / "logo.svg"
    logo.parent.mkdir(parents=True, exist_ok=True)
    logo.write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    out = run("render_support.py", store=store_copy).stdout
    corporate = out[out.index("<h1>Corporate</h1>"):out.index("<h1>Non-profit</h1>")]
    assert "National Science Foundation" in corporate
    assert '<img src="/theme/img/organizations/nsf/logo.svg" alt="" />' in corporate


@pytest.mark.ai_generated
def test_a_grant_to_someone_else_is_not_our_support(store_copy):
    """The store records BMBF's awards to Michael Hanke because they fund
    DataLad; listing them made BMBF a supporter of the center.  A grant is
    listed once it names a CON member, in a role other than the funder's."""
    f = store_copy / "metadata/records/XYZGrant/a-grant-to-others.yaml"
    member = sorted(members())[0]
    d = {"pid": "xyzrins:grants/a-grant-to-others", "title": "A grant to others",
         "schema_type": "xyzri:XYZGrant",
         "attributed_to": [{"object": "ror:01cwqze88", "roles": ["marcrel:fnd"]},
                           {"object": "xyzrins:persons/nobody-of-ours",
                            "roles": ["obo:NCIT_C19924"]},
                           # funding it would not make a member its recipient
                           {"object": member, "roles": ["marcrel:fnd"]}]}
    f.write_text(yaml.safe_dump(d))
    p = run("render_support.py", store=store_copy)
    assert "A grant to others" not in p.stdout
    assert "a-grant-to-others is not listed" in p.stderr
    for ours_too in (member, "ror:04tfhh831"):    # a member, or CON itself
        d["attributed_to"][1]["object"] = ours_too
        f.write_text(yaml.safe_dump(d))
        assert "A grant to others" in run("render_support.py", store=store_copy).stdout


def ours():
    """The publication records with a CON member among their authors: those
    the page lists."""
    members = set()
    for f in (STORE / "metadata/records/XYZPerson").glob("*.yaml"):
        d = yaml.safe_load(f.read_text())
        if any(a.get("predicate") == "dlthings:tier"
               and a.get("value") in ("Centroids", "Emeritus")
               for a in d.get("attributes") or []):
            members.add(d["pid"])
    every = [yaml.safe_load(f.read_text())
             for f in (STORE / "metadata/records/XYZPublication").glob("*.yaml")]
    # a preprint whose published record names it is listed with that one
    folded = {i["object"] for d in every for i in d.get("influenced_by") or []
              if any(r.endswith("296e863e-7361-47ee-b337-e51a7e6bfe8d")
                     for r in i.get("roles") or [])}
    return [d for d in every
            if any(a.get("object") in members for a in d.get("attributed_to") or [])
            and d["pid"] not in folded]


@pytest.mark.ai_generated
def test_publications_lists_every_record_once_in_its_section():
    out = run("render_publications.py").stdout
    assert out.count('<span class="pub-title">') == len(ours())
    heads = re.findall(r"<h2>(.*?)</h2>", out)
    assert heads == ["Papers and reports", "Posters", "Talks", "Datasets"]
    sections = dict(zip(heads, re.split(r"<h2>.*?</h2>", out)[1:]))
    assert "Ecosystem of Standards in Neuroscience" in sections["Posters"]
    assert "DataLad: distributed system" in sections["Papers and reports"]
    # the Talks menu item is gone; its site is reached from here
    assert "centerforopenneuroscience/talks/\">Talks site</a>" in out
    # the static lists are what publications.js replaces
    assert 'data-pub-app=""' in out


@pytest.mark.ai_generated
def test_a_publication_names_its_projects_and_a_partial_author_list_says_so():
    out = run("render_publications.py").stdout
    joss = next(li for li in out.split("<li>") if "DataLad: distributed system" in li)
    # generated_by DataLad, which has an entry on the projects page
    assert re.search(r'Projects: <a href="/projects#datalad_">DataLad</a>', joss)
    assert "https://doi.org/10.21105/joss.03262" in joss
    # its full list, from Crossref: no "Authors include"
    assert "Authors include" not in joss and "Benjamin Poldrack" in joss
    # this record names only the authors with person records
    partial = next(li for li in out.split("<li>") if "NeuroDebian: versatile platform" in li)
    assert "Authors include " in partial
    # a record with the full bibo:authorList shows it as it is
    poster = next(li for li in out.split("<li>") if "Ecosystem of Standards" in li)
    assert "Authors include" not in poster and "(34 authors)" in poster
    assert "Oliver Rübel" in poster and "Yaroslav O. Halchenko" in poster


@pytest.mark.ai_generated
def test_publications_list_only_works_with_a_con_member():
    """The page says affiliated faculty and collaborators are listed only for
    works joint with CON members; a preprint of Poline's alone is not."""
    out = run("render_publications.py").stdout
    assert "federated multisite studies" not in out
    assert "Gaussian Process Model of Human Electrocorticographic" not in out
    assert '<a href="/whoweare#collaborators_">collaborators</a>' in out


@pytest.mark.ai_generated
def test_publications_mark_preprints_and_shorten_long_author_lists():
    out = run("render_publications.py").stdout
    li = [x for x in out.split("<li>") if "Behaviorally-relevant features" in x]
    # the paper, linking its preprint and its data, and the dataset; the
    # preprint itself is not listed apart, as a CV would not
    assert len(li) == 2
    paper = next(x for x in li if "s41467-026-76599-w" in x)
    # PAPER, then a filled PREPRINT that links to the preprint it was
    assert paper.startswith(
        '<span class="pub-type pub-type-paper">paper</span> '
        '<a class="pub-type pub-type-preprint" '
        'href="https://doi.org/10.1101/2024.11.26.624178"')
    assert "pub-type-open" not in paper and "[PREPRINT]" not in paper
    assert ('<a class="pub-tag" href="https://openneuro.org/datasets/ds007942/versions/1.0.0">'
            '[OPENNEURO:ds007942]</a>') in paper
    datasets = out[out.index("<h2>Datasets</h2>"):]
    assert "OPENNEURO:ds007942" in datasets
    # a dataset OpenNeuro released before it minted DOIs, by its accession,
    # after the paper it backs
    ak6 = next(x for x in datasets.split("<li>") if "openneuro.org/datasets/ds000241" in x)
    assert "OPENNEURO:ds000241" in ak6
    classes = next(x for x in out.split("<li>")
                   if "Representation of biological classes" in x)
    assert "[OPENNEURO:ds000241]</a>" in classes
    # a preprint with no published version yet is listed, and says so IN
    # PLACE of "paper", open rather than filled
    stamped = next(x for x in out.split("<li>") if "STAMPED principles" in x)
    assert stamped.startswith(
        '<span class="pub-type pub-type-preprint pub-type-open">preprint</span> ')
    assert "pub-type-paper" not in stamped
    # every entry says what it is, under a heading that says it too
    entries = [x for x in out.split("<li>")[1:] if 'class="pub-title"' in x]
    assert entries and all(x.startswith('<span class="pub-type pub-type-')
                           for x in entries)
    # 274 authors: the first, last and ours, with the count
    census = next(x for x in out.split("<li>") if "mammalian primary motor cortex" in x)
    assert "(274 authors)" in census and "&#8230;" in census
    assert '/whoweare#yaroslav_o_halchenko_' in census
    # a poster Zotero records as a poster is among the posters
    posters = out[out.index("<h2>Posters</h2>"):out.index("<h2>Talks</h2>")]
    assert "Fantastic containers and how to tame them" in posters


@pytest.mark.ai_generated
def test_projects_page_lists_a_projects_publications(projects):
    """The count is on the page; the entries come from the JSON when the
    list is opened, so the two must agree."""
    entry = projects[projects.index('id="datalad"'):]
    entry = entry[:entry.index('<div class="row">')]
    pubs = entry[entry.index('<details class="publications"'):]
    assert 'data-pub-filter="project=datalad"' in pubs
    m = re.search(r"<summary>(\d+) publications \((.*?)\)</summary>", pubs)
    data = json.loads(run("render_publications.py", "--json").stdout)
    mine = [e for e in data["publications"] if "datalad" in e["projects"]]
    assert int(m.group(1)) == len(mine)
    # and how many of each: a reader can tell papers from talks before opening
    talks = sum(e["type"] == "talk" for e in mine)
    assert f"{talks} talks" in m.group(2)
    # without JavaScript, the same filter on the publications page
    assert 'href="/publications?project=datalad"' in pubs


@pytest.mark.ai_generated
def test_whoweare_lists_a_persons_publications(whoweare):
    entry = whoweare[whoweare.index("<h3>Yaroslav O. Halchenko</h3>"):]
    entry = entry[:entry.index('<div class="row">')]
    m = re.search(r'data-pub-filter="person=yaroslav-halchenko">\s*'
                  r'<summary>(\d+) publications \(', entry)
    data = json.loads(run("render_publications.py", "--json").stdout)
    assert int(m.group(1)) == sum("yaroslav-halchenko" in e["people"]
                                  for e in data["publications"])


@pytest.mark.ai_generated
def test_publications_json_holds_every_record_and_what_it_names():
    data = json.loads(run("render_publications.py", "--json").stdout)
    assert len(data["publications"]) == len(ours())
    dates = [e["date"] for e in data["publications"]]
    assert dates == sorted(dates, reverse=True)
    for e in data["publications"]:
        assert e["type"] in data["types"]
        assert set(e["projects"]) <= set(data["projects"])
        assert set(e["people"]) <= set(data["people"])
    joss = next(e for e in data["publications"]
                if e["title"].startswith("DataLad: distributed system"))
    assert "datalad" in joss["projects"] and joss["authors_complete"]
    assert data["projects"]["datalad"] == ["DataLad", "/projects#datalad_"]


@pytest.mark.ai_generated
def test_publications_js_filters(tmp_path):
    """The filter publications.js applies in the browser, run under node."""
    node = shutil.which("node")
    if not node:
        pytest.skip("no node")
    data = tmp_path / "p.json"
    data.write_text(run("render_publications.py", "--json").stdout)
    js = r"""
    const P = require(process.argv[1]);
    const d = JSON.parse(require("fs").readFileSync(process.argv[2]));
    const n = f => P.filter(d, f).length, all = d.publications.length;
    console.log(JSON.stringify({
      all, none: n({}),
      talk: n({type: "talk"}),
      talks: d.publications.filter(e => e.type === "talk").length,
      datalad: n({project: "datalad"}),
      words: n({q: "DATALAD distributed"}),
      accent: n({q: "Halchenko"}) === n({q: "halchénko"}),
      range: n({year: "2015-2020"}),
      inrange: d.publications.filter(e => e.year >= "2015" && e.year <= "2020").length,
      open: n({year: "2020-"}),
      since: d.publications.filter(e => e.year >= "2020").length,
      parsed: P.parse("?project=datalad&q=a+b&bogus=1"),
      query: P.query({q: "a b", type: "", person: "x"}),
      objective: n({objective: "cross-standards-harmonization"}),
      objectiveWant: d.publications.filter(e => e.objectives.includes("cross-standards-harmonization")).length,
    }));
    """
    r = subprocess.run([node, "-e", js, str(HERE / "theme/static/js/publications.js"),
                        str(data)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    assert got["none"] == got["all"]
    assert got["talk"] == got["talks"] > 0
    assert got["datalad"] > 5
    assert 1 <= got["words"] < got["datalad"] + 5
    assert got["accent"]
    assert got["range"] == got["inrange"] > 0
    assert got["open"] == got["since"] > 0
    assert got["parsed"] == {"project": "datalad", "q": "a b"}
    assert got["query"] == "q=a%20b&person=x"
    assert got["objective"] == got["objectiveWant"] > 0


@pytest.mark.ai_generated
def test_a_publication_naming_an_objective_is_listed_under_it():
    out = run("render_objectives.py", "--page").stdout
    heads = re.findall(r"<h2>(.*?)</h2>", out)
    sections = dict(zip(heads, re.split(r"<h2>.*?</h2>", out)[1:]))
    connect = sections["Connect tools, standards, and communities"]
    assert "Ecosystem of Standards in Neuroscience" in connect
    assert "Ecosystem of Standards" not in sections["Preserve research artifacts"]


@pytest.mark.ai_generated
def test_publications_filter_and_load_on_demand_in_a_browser(served_site):
    """publications.js, where it runs: the listing narrows as one types and
    keeps its filters in the address; the list under a project or a person
    fetches nothing until opened, and then shows as many as its summary
    says."""
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        browser = _browser(p)
        pg = browser.new_page(viewport={"width": 1280, "height": 900})
        errors, fetched = [], []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("request", lambda r: fetched.append(r.url))

        pg.goto(f"{served_site}/publications?project=datalad")
        pg.wait_for_selector(".pub-filters")
        assert pg.input_value("select[name=project]") == "datalad"
        some = len(pg.query_selector_all(".pub-results li"))
        assert 5 < some < 100
        pg.select_option("select[name=project]", "")
        everything = len(pg.query_selector_all(".pub-results li"))
        assert everything > some
        pg.fill("input[name=q]", "distributed system")
        pg.wait_for_function(
            "n => document.querySelectorAll('.pub-results li').length < n",
            arg=everything)
        assert "q=distributed%20system" in pg.url
        assert "DataLad: distributed system" in pg.inner_text(".pub-results")
        # the sidebar follows the filtered groups, type then year, and a
        # click on it keeps the filters in the address
        tops = pg.eval_on_selector_all("#full-toc > ul > li > a",
                                       "els => els.map(e => e.textContent)")
        assert tops and set(tops) <= {"Papers and reports", "Posters", "Talks"}
        year = pg.eval_on_selector("#full-toc li li > a", "e => e.getAttribute('href')")
        pg.eval_on_selector("#full-toc li li > a", "e => e.click()")
        assert pg.url.endswith("?q=distributed%20system" + year)

        for page, key in (("projects", "project=datalad"),
                          ("whoweare", "person=yaroslav-halchenko")):
            fetched.clear()
            pg.goto(f"{served_site}/{page}")
            pg.wait_for_load_state("load")
            assert not [u for u in fetched if u.endswith(".json")], \
                f"{page}: fetched the publications before any list was opened"
            d = f'details[data-pub-filter="{key}"]'
            n = int(pg.inner_text(f"{d} > summary").split()[0])
            pg.eval_on_selector(d, "el => { el.open = true; }")
            pg.wait_for_selector(f"{d} .pub-slot li")
            assert len(pg.query_selector_all(f"{d} .pub-slot li")) == n
            # a mixed list says what each entry is
            assert len(pg.query_selector_all(
                f"{d} .pub-slot li > .pub-type:first-child")) == n
            # and links each recording, as the Talks site does
            assert pg.query_selector_all(f"{d} .pub-slot li a.pub-alt[href*='tube.centerforopenneuroscience.org']")
        assert not errors, errors
        browser.close()


@pytest.mark.ai_generated
@pytest.mark.parametrize("issued,want", [("2022", "2022"), ("2022-03", "2022-03"),
                                         ("2022/03/01", "2022-03-01"),
                                         ("2009-5-12", "2009-05-12"),
                                         ("12/2022", "2022-12")])
def test_publication_dates_in_every_shape_zotero_gives(issued, want):
    """`12/2022` once came out as the year "12/2" -- and as a sidebar entry."""
    from conrecords import publication_date
    d = {"attributes": [{"predicate": "dcterms:issued", "value": issued}]}
    assert publication_date(d) == want


@pytest.mark.ai_generated
def test_every_publication_has_a_year_and_a_talk_without_slides_links_its_recording():
    data = json.loads(run("render_publications.py", "--json").stdout)
    assert all(re.fullmatch(r"\d{4}", e["year"]) for e in data["publications"])
    talk = next(e for e in data["publications"]
                if e["title"].startswith("DataLad-Registry: Bringing Benefits"))
    assert talk["url"] == talk["video"]
    assert "tube.centerforopenneuroscience.org" in talk["url"]


@pytest.mark.ai_generated
def test_publications_summary_names_each_type():
    from conrecords import publications_summary
    assert publications_summary(["talk"]) == "1 publication (1 talk)"
    assert (publications_summary(["talk", "paper", "talk"])
            == "3 publications (1 paper, 2 talks)")


@pytest.mark.ai_generated
def test_datalad_lists_its_publications_and_components_not_its_description(projects):
    """The hand-kept list under DataLad's description is gone: its papers are
    in the publications list, its extensions among the components."""
    entry = projects[projects.index('id="datalad"'):]
    entry = entry[:entry.index('<div class="row">')]
    assert "JOSS paper" not in entry
    comps = entry[entry.index('class="components"'):]
    assert "datalad-container" in comps and "datalad-fuse" in comps


@pytest.mark.ai_generated
def test_publications_js_groups_by_type_then_year(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("no node")
    data = tmp_path / "p.json"
    data.write_text(run("render_publications.py", "--json").stdout)
    js = r"""
    const P = require(process.argv[1]);
    const d = JSON.parse(require("fs").readFileSync(process.argv[2]));
    const g = P.group(d.publications, d, ["type", "year"]);
    console.log(JSON.stringify({
      top: g.map(x => x.label),
      years: g[0].children.map(x => x.label),
      ids: g[2].children.slice(0, 1).map(x => x.id),
      n: g.reduce((a, x) => a + x.children.reduce((b, y) => b + y.rows.length, 0), 0),
      all: d.publications.length,
      toc: P.sidebar(g),
    }));
    """
    r = subprocess.run([node, "-e", js, str(HERE / "theme/static/js/publications.js"),
                        str(data)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    assert got["top"] == ["Papers and reports", "Posters", "Talks", "Datasets"]
    assert got["years"] == sorted(got["years"], reverse=True)
    assert got["ids"][0].startswith("pub-talk-")
    assert got["n"] == got["all"]
    # the theme's sidebar markup: one nested list per type
    assert got["toc"].startswith("<ul class='nav bs-docs-sidenav'>")
    assert got["toc"].count("<ul class='nav'>") == 4


@pytest.mark.ai_generated
def test_a_talk_names_its_slides_and_recording_after_its_title():
    out = run("render_publications.py").stdout
    li = next(x for x in out.split("<li>") if "DataLad - Research Data Management" in x)
    start = li.index('class="pub-title"')
    title = li[start:li.index("</span>", start)]
    assert '>PDF</a>)' in title and "CONTube</a>)" in title


@pytest.mark.ai_generated
def test_publications_sidebar_survives_filtering_and_scrolling(served_site):
    """A short filtered list (?q=YODA) let the footer into view, and the
    theme hid the sidebar whenever the footer showed -- on the first
    scroll, and for good after Clear.  Filter, scroll, clear, pick from the
    dropdowns and the sidebar, and watch the console the whole time."""
    pw = pytest.importorskip("playwright.sync_api")
    visible = ("() => { const t = document.getElementById('full-toc');"
               " return !!t && getComputedStyle(t).display !== 'none'"
               " && t.getBoundingClientRect().height > 0; }")
    tops = ("() => [...document.querySelectorAll('#full-toc > ul > li > a')]"
            ".map(a => a.textContent)")
    with pw.sync_playwright() as p:
        browser = _browser(p)
        pg = browser.new_page(viewport={"width": 1280, "height": 900})
        problems = []
        pg.on("pageerror", lambda e: problems.append(str(e)))
        pg.on("console", lambda m: m.type in ("error", "warning")
              and problems.append(f"{m.type}: {m.text}"))

        pg.goto(f"{served_site}/publications?q=YODA")
        pg.wait_for_selector(".pub-results li")
        assert pg.evaluate(visible)
        pg.mouse.move(700, 500)
        pg.mouse.wheel(0, 400)
        pg.wait_for_timeout(600)
        assert pg.evaluate(visible), "the sidebar went away on a short page"

        pg.click("button[type=reset]")
        pg.wait_for_timeout(600)
        assert pg.evaluate(visible), "Clear did not bring the sidebar back"
        assert pg.evaluate(tops) == ["Papers and reports", "Posters", "Talks", "Datasets"]

        pg.select_option("select[name=type]", "talk")
        pg.wait_for_timeout(300)
        assert pg.evaluate(tops) == ["Talks"]
        pg.select_option("select[name=type]", "")
        pg.fill("input[name=q]", "datalad")
        pg.wait_for_timeout(400)
        assert pg.evaluate(visible)
        for href in pg.eval_on_selector_all("#full-toc a",
                                            "els => els.map(a => a.getAttribute('href'))")[:6]:
            pg.eval_on_selector(f"#full-toc a[href='{href}']", "a => a.click()")
            pg.wait_for_timeout(250)
            assert pg.url.endswith("?q=datalad" + href), pg.url
            assert pg.evaluate(visible)
        # scrolled to the very bottom the sidebar may step aside for the
        # footer, and comes back on the way up
        pg.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        pg.wait_for_timeout(500)
        pg.evaluate("window.scrollTo(0, 0)")
        pg.wait_for_timeout(500)
        assert pg.evaluate(visible)
        assert not problems, problems
        browser.close()


@pytest.mark.ai_generated
def test_navbar_brand_is_the_con_mark_and_the_menu_fits_one_row(served_site):
    """The full name beside the brand icon plus a seventh menu item wrapped
    the menu onto a second row.  The CON mark alone, named on hover."""
    pw = pytest.importorskip("playwright.sync_api")
    assert (HERE / "theme/static/img/logos/logo_con_white.svg").is_file()
    with pw.sync_playwright() as p:
        browser = _browser(p)
        for width in (1400, 1280, 992, 800):
            pg = browser.new_page(viewport={"width": width, "height": 700})
            pg.goto(f"{served_site}/publications")
            brand = pg.query_selector(".navbar-brand.con-brand")
            assert brand.get_attribute("title") == "Center for Open Neuroscience"
            assert pg.eval_on_selector(".con-brand img", "i => i.naturalWidth") > 0
            h = pg.evaluate("() => document.querySelector('.navbar').offsetHeight")
            assert h <= 60, f"{width}px: the navbar is {h}px tall -- wrapped"
            pg.close()
        browser.close()


@pytest.mark.ai_generated
def test_publications_are_cached_under_the_datas_own_version(tmp_path):
    """A browser keeps the publications for its session; the corrected
    years stayed unseen there because nothing told it the data changed."""
    out = _build(tmp_path)
    data = (HERE / "theme/static/data/publications.json").read_bytes()
    want = hashlib.sha256(data).hexdigest()[:12]
    page = (out / "publications.html").read_text()
    assert f'publications.js" data-version="{want}"' in page


@pytest.mark.ai_generated
def test_objectives_list_and_filter_the_publications_that_serve_them():
    data = json.loads(run("render_publications.py", "--json").stdout)
    assert len(data["objectives"]) == len(current_objectives())
    # through its projects: the BIDS paper serves the standards objective
    bids = next(e for e in data["publications"] if "bids" in e["projects"])
    assert "cross-standards-harmonization" in bids["objectives"]
    out = run("render_objectives.py", "--page").stdout
    m = re.search(r'data-pub-filter="objective=cross-standards-harmonization">\s*'
                  r"<summary>(\d+) publications", out)
    assert int(m.group(1)) == sum("cross-standards-harmonization" in e["objectives"]
                                  for e in data["publications"])


@pytest.mark.ai_generated
def test_a_heading_links_to_itself_and_the_sidebar_follows(served_site):
    """Clicking a heading puts it at the top, its #fragment in the address,
    and the sidebar on it -- on a built page and on the publications that
    publications.js renders."""
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        browser = _browser(p)
        pg = browser.new_page(viewport={"width": 1400, "height": 900})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        for page, hook in (("projects", "archives_"), ("whoweare", "partners_"),
                           ("publications", "pub-talk")):
            pg.goto(f"{served_site}/{page}")
            pg.wait_for_selector(f"#{hook} > a.heading-link")
            pg.eval_on_selector(f"#{hook} > a.heading-link", "a => a.click()")
            pg.wait_for_function(
                "h => document.querySelector('#full-toc li.active > a[href=\"#' + h + '\"]')",
                arg=hook, timeout=5000)
            assert pg.url.endswith("#" + hook)
            top = pg.eval_on_selector(f"#{hook}", "e => e.getBoundingClientRect().top")
            assert 40 <= top <= 90, f"{page}: #{hook} landed at {top}px"
        assert not errors, errors
        browser.close()


@pytest.mark.ai_generated
def test_stamped_draws_on_projects_it_is_no_component_of(projects):
    stamped = projects[projects.index('id="stamped"'):]
    stamped = stamped[:stamped.index('<div class="row">')]
    block = stamped[stamped.index("4 projects it draws on"):]
    block = block[:block.index("</ul>")]
    assert all(n in block for n in ("ReproNim", "DANDI", "EMBER", "OpenNeuro"))
    for pid in ("repronim", "dandi", "ember", "openneuro"):
        e = projects[projects.index(f'id="{pid}"'):]
        assert "STAMPED Principles</a>:" not in e[:e.index('<div class="row">')]


@pytest.mark.ai_generated
def test_project_descriptions_link_records_by_pid_and_resolve_here(projects):
    """The store writes href="xyzrins:projects/nwb"; none may reach the page."""
    assert 'href="xyzrins:' not in projects
    # DANDI's description names NWB that way (BIDS's did, until the store
    # pointed that link at nwb2bids, which has no entry on the page)
    dandi = projects[projects.index('id="dandi"'):]
    assert 'href="#nwb_"' in dandi[:dandi.index('<div class="row">')]


@pytest.mark.ai_generated
def test_support_is_in_sections_with_a_sidebar():
    out = run("render_support.py").stdout
    heads = re.findall(r"<h1>(.*?)</h1>", out)
    # never "Other", where a funder goes whose record has no dcterms:type
    # the page knows.  That makes this test, on the store update's pull
    # request, what asks for the store to say what the new funder is.
    assert heads == ["Institutional", "Federal", "Corporate", "Non-profit"]
    assert '<meta name="table_of_contents" content="true" />' in out
    # a funder's heading is a link to the funder, so not a sidebar entry
    assert '<h2 data-hidden-from-toc="true"><a href="https://www.nih.gov">' in out
    corporate = out[out.index("<h1>Corporate</h1>"):]
    assert "Meta" in corporate and "National Institutes of Health" not in corporate


@pytest.mark.ai_generated
def test_related_projects_sort_regardless_of_case(whoweare):
    """"annextube" belongs among the A's, not after every capitalized name."""
    for body in re.findall(r'<ul class="related-list">(.*?)</ul>', whoweare, re.S):
        # less the label that says what each is
        names = [re.sub(r"<[^>]+>", "", re.sub(r'<span class="pub-type[^>]*>[^<]*</span> ',
                                               "", i)).split(" &#8212;")[0]
                 for i in re.findall(r"<li>(.*?)</li>", body, re.S)]
        assert names == sorted(names, key=str.casefold), names


@pytest.mark.ai_generated
def test_section_intro_links_a_project_by_pid(projects):
    """The OHBM 2020 virtual posters link to their own entry on the page."""
    assert ('<a href="#ohbm_2020_posters_">virtual posters venue</a>') in projects
    assert 'href="xyzrins:' not in projects


@pytest.mark.ai_generated
def test_publications_end_with_their_doi():
    out = run("render_publications.py").stdout
    paper = next(x for x in out.split("<li>") if "s41467-026-76599-w" in x)
    meta = re.search(r'<span class="pub-meta">(.*?)</span>', paper).group(1)
    assert meta.endswith(
        '<a class="pub-doi" href="https://doi.org/10.1038/s41467-026-76599-w">'
        'doi:10.1038/s41467-026-76599-w</a>')


@pytest.mark.ai_generated
@pytest.mark.parametrize("identifiers,attributes", [
    (["0000-0002-1500-2143"], []),                                     # typed only
    (["0000-0002-1500-2143"], ["https://orcid.org/0000-0002-1500-2143"]),  # both
    ([], ["https://orcid.org/0000-0002-1500-2143"]),                   # attribute only
    (["0000-0002-1500-2143"], ["https://orcid.org/0000-0001-6755-0259"]),  # they differ
])
def test_an_orcid_is_linked_once_wherever_the_record_keeps_it(identifiers, attributes):
    """The store keeps an ORCID as a typed identifier; imported records
    still carry it as the `dlthings:orcid` attribute, and some have both.
    Reading only the attribute left the hand-written records (Brock Wester,
    Tek Raj Chhetri, Ben Dichter...) without their link.  Where the two
    disagree, the identifier is the one linked."""
    from render_whoweare import contact_links

    person = {
        "identifiers": [{"schema_type": "xyzri:ORCID", "creator": "ror:04fa4r544",
                         "notation": n} for n in identifiers],
        "attributes": [{"predicate": "dlthings:orcid", "value": v}
                       for v in attributes],
    }
    assert contact_links(person) == [
        '<a href="https://orcid.org/0000-0002-1500-2143" class="orcid">ORCID</a>']


@pytest.mark.ai_generated
def test_a_project_shows_its_rrid_as_text_to_copy(projects):
    """An RRID is cited by pasting it into a paper, so the page shows the
    identifier itself, `RRID:SCR_003931`, as text of its own -- not inside
    the link, where a click would navigate instead of selecting -- next to
    a chip that leads to the registry's record."""
    import render_projects

    strip = re.search(r'<h2 id="datalad">.*?<p class="project-meta"><small>(.*?)</small>',
                      projects, re.S).group(1)
    assert ('<a href="https://scicrunch.org/resolver/RRID:SCR_003931" class="rrid" '
            'title="DataLad RRID record">DataLad RRID record</a>'
            '<span class="rrid-id">RRID:SCR_003931</span></span>') in strip
    shown = re.findall(r'class="rrid" [^>]*>[^<]*</a><span class="rrid-id">([^<]+)</span>',
                       projects)
    assert len(shown) > 10 and len(shown) == projects.count('class="rrid-id"')
    assert all(re.fullmatch(r"RRID:SCR_\d{6}", r) for r in shown), shown

    rrid_of = render_projects.rrid_of
    assert rrid_of({"identifiers": [{"notation": "datalad"},
                                    {"notation": "RRID:AB_2298772"}]}) == "RRID:AB_2298772"
    # not every authority writes PREFIX_number
    assert rrid_of({"identifiers": [{"notation": "RRID:MGI:5651135"}]}) == "RRID:MGI:5651135"
    for other in ({}, {"identifiers": [{"notation": "SCR_003931"}]},
                  {"identifiers": [{"notation": 'RRID:"><script>'}]}):
        assert rrid_of(other) is None
