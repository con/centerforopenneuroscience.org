# SPDX-FileCopyrightText: 2026 Yaroslav Halchenko <yaroslav.o.halchenko@dartmouth.edu>
# SPDX-License-Identifier: MIT
#
# Generated with Claude Code 2.1.295 / Claude Opus 5
"""Plumbing shared by the scripts that read the record store.

Every script here had its own copy of the store-location preamble and of
`attrs`/`one`, and the two renderers had their own copy of the
well-formedness guard.  Copies drift: `render_projects.py --show-order`
re-derived the sort order and silently disagreed with the page once the
renderer learned to group children under their parent, and the same shape of
bug was sitting in `render_whoweare.py`.  One copy, imported.
"""
import functools
import html
import os
import pathlib
import re
import string
import sys
import xml.etree.ElementTree as ET

try:
    import yaml
except ImportError:
    sys.exit("PyYAML is required")

HERE = pathlib.Path(__file__).resolve().parent.parent

# The record store.  It is a submodule of this repo, so the default needs no
# configuration; CON_RECORD_STORE overrides it for working against another
# checkout.  An absolute path baked into a script is not reproducible and not
# portable -- see STAMPED.
STORE_ROOT = pathlib.Path(os.environ.get("CON_RECORD_STORE",
                                         HERE / "sourcedata/con-site-specific"))
RECORDS = STORE_ROOT / "metadata/records"
INTROS = HERE / "content/section-intros.yaml"

# whoweare's blocks of people, in page order.  Here rather than in
# render_whoweare.py because the projects page lists people too, and
# render_whoweare already imports render_projects.
TIERS = ["Centroids", "Collaborators", "Affiliated Faculty", "Emeritus",
         "Emeritus Collaborators"]
# the tiers of CON's own members, past and present: a publication is listed
# only with one of them among its authors -- an affiliated faculty member's or
# a collaborator's own work is theirs to list
MEMBER_TIERS = {"Centroids", "Emeritus"}


def attrs(d, pred):
    return [a["value"] for a in (d.get("attributes") or [])
            if a.get("predicate") == pred]


def one(d, pred):
    v = attrs(d, pred)
    return v[0] if v else None


def person_name(d):
    """The page's own spelling of a person, parentheticals and all.

    A record whose given and family names already compose the name carries
    neither `display_label` nor `formatted_name` (the store's AGENTS.md says
    to leave them out).
    """
    return (d.get("display_label") or one(d, "dlthings:formatted_name")
            or f'{d["given_name"]} {d["family_name"]}')


def role_labels():
    """role pid -> printable label, from the XYZAgentRole records.

    The alternative was a map in this file, which would go stale silently;
    the records already carry `display_label` for all eighteen.
    """
    out = {}
    for f in sorted((RECORDS / "XYZAgentRole").glob("*.yaml")):
        d = yaml.safe_load(f.read_text())
        if d.get("display_label"):
            out[d["pid"]] = d["display_label"]
    return out


def load_yaml(path):
    with open(path) as fh:
        return yaml.safe_load(fh) or {}


def toc_hook(text):
    """The anchor the table-of-contents extension will actually produce.

    It OVERWRITES every explicit id= with a hook derived from the heading
    text, so an in-page link built from a record slug would point at an id
    that does not survive the build.  This mirrors
    jinjaext/table_of_contents.py: parse_hook_from_text + the trailing "_"
    that produce_new_hook appends.
    """
    h = text.strip().replace(" ", "_").lower()
    h = h.replace("/:", ":").replace("/", ":").replace(":", "_")
    for tok in string.punctuation.replace("_", ""):
        h = h.replace(tok, "")
    return h.strip("_") + "_"



def members():
    """The pids of CON's members, past and present."""
    out = set()
    for f in sorted((RECORDS / "XYZPerson").glob("*.yaml")):
        d = load_yaml(f)
        if one(d, "dlthings:tier") in MEMBER_TIERS:
            out.add(d["pid"])
    return out


# the role a published record names its preprint with, in influenced_by
PREPRINT_ROLE = "xyzrins:entity-roles/296e863e-7361-47ee-b337-e51a7e6bfe8d"


def preprint_of(d):
    """The pid of the preprint a published record names, or None."""
    return next((i["object"] for i in d.get("influenced_by") or []
                 if PREPRINT_ROLE in (i.get("roles") or [])), None)


def datasets_of(d):
    """The pids of the datasets a publication draws on."""
    return [i["object"] for i in d.get("influenced_by") or []
            if not i.get("roles")
            and str(i.get("object", "")).startswith("xyzrins:publications/")]


@functools.lru_cache(maxsize=None)
def all_publications():
    """pid -> record, for every publication record, listed or not."""
    return {d["pid"]: d for d in (load_yaml(f) for f in
                                  sorted((RECORDS / "XYZPublication").glob("*.yaml")))}


def with_preprint(d):
    """A published record and the preprint it was, as one work.

    The site shows the two as one entry -- in every list, and as one node in
    a graph -- so whoever wrote it and whatever project produced it are
    those of either record.  The store knows authors only as far as each
    record names them, and a co-author or a project is sometimes named on
    the preprint alone.
    """
    was = all_publications().get(preprint_of(d))
    return [d, was] if was else [d]


def publication_people(d):
    """The pids of those it is attributed to, on it or on its preprint."""
    return list(dict.fromkeys(a.get("object") for r in with_preprint(d)
                              for a in r.get("attributed_to") or []
                              if a.get("object")))


def publications():
    """Every publication with a CON member among its authors, newest first;
    an undated one last.  A preprint whose published version is here is not
    one of them: the paper links to it instead, as a CV does.

    The store also holds works only an affiliated faculty member or a
    collaborator wrote -- imported with a project of theirs, or from their
    own bibliography -- and the publications page says those are not
    listed.  Filtering here keeps every count and list that says so.

    Here rather than in render_publications.py because the projects page
    lists each project's publications too, and render_publications imports
    render_projects for its anchors.
    """
    ours, every = members(), all_publications().values()
    published = {preprint_of(d) for d in every}
    out = [d for d in every
           if any(who in ours for who in publication_people(d))
           and d["pid"] not in published]
    return sorted(out, key=lambda d: (publication_date(d) or "", d["title"]),
                  reverse=True)


def publication_date(d):
    """When it was given (a talk, a poster) or else issued, as YYYY[-MM[-DD]]."""
    gen = [g["at_time"] for g in d.get("generated_by") or [] if g.get("at_time")]
    when = str(gen[0] if gen else one(d, "dcterms:issued") or "")
    # Zotero's dates come as 2022, 2022-03, 2022/03/01, 2009-5-12 and 12/2022
    parts = [x for x in re.split(r"[-/]", when[:10]) if x]
    if len(parts) == 2 and len(parts[1]) == 4:
        parts.reverse()                                  # MM/YYYY
    if not parts or len(parts[0]) != 4:
        return when or None
    return "-".join([parts[0]] + [x.zfill(2) for x in parts[1:3]])


def publication_url(d):
    """Its own page, else its DOI, else the first web address it carries --
    and for a talk with none of those, its slides or else its recording."""
    ids = d.get("identifiers") or []
    doi = next((i["notation"] for i in ids if i.get("schema_type") == "dlthings:DOI"), None)
    return (one(d, "foaf:homepage")
            or (f"https://doi.org/{doi}" if doi else None)
            or next((i["notation"] for i in ids
                     if str(i.get("notation", "")).startswith("http")), None)
            or one(d, "dcat:downloadURL")
            or one(d, "schema:video"))


# a publication's kind -> what a reader is told it is; anything else is a paper
PUBLICATION_TYPES = {"fabio:ConferencePoster": "poster", "bibo:Slideshow": "talk",
                     "fabio:Dataset": "dataset"}
# in the order a summary lists them
TYPE_ORDER = ["paper", "preprint", "poster", "talk", "dataset"]


def publication_type(d):
    return PUBLICATION_TYPES.get(d.get("kind"), "paper")


def publication_label(d):
    """What its label says, which is what a summary counts: its type, but
    "preprint" for a paper not (yet) published -- the label that entry
    wears in place of "paper", so "5 papers" must not include it."""
    return "preprint" if is_preprint(d) else publication_type(d)


def is_preprint(d):
    """A paper not (yet) peer reviewed: still listed among the papers, and
    marked as what it is."""
    return d.get("kind") == "fabio:Preprint"


def publication_doi(d):
    """Its DOI, also where the store has it only as a doi.org address."""
    for i in d.get("identifiers") or []:
        n = str(i.get("notation", ""))
        if i.get("schema_type") == "dlthings:DOI":
            return n
        m = re.match(r"https?://(?:dx\.)?doi\.org/(10\..+)$", n)
        if m:
            return m.group(1)
    return None


def accession(d):
    """A dataset's identifier in its archive, as OPENNEURO:ds000241 or
    DANDI:000027."""
    return next((i["notation"] for i in d.get("identifiers") or []
                 if re.match(r"(OPENNEURO|DANDI):\S+$", str(i.get("notation", "")))), None)


NEUROSCHEMA = "https://neuroschema.org/ecosystem/"


def neuroschema_id(d):
    """The id of its node in NeuroSchema's ecosystem graph, where the record
    carries one: `bids` of the identifier `neuroschema:bids` (the store's
    docs/metadata-curation.md, "An id in NeuroSchema")."""
    for i in d.get("identifiers") or []:
        m = re.match(r"neuroschema:([a-z0-9][a-z0-9-]*)$", str(i.get("notation", "")))
        if m:
            return m.group(1)
    return None


def neuroschema_details(node, name, indent):
    """A closed "NeuroSchema graph" that con-embed.js fills when opened.

    NeuroSchema's own picture of the thing: the standards, archives and
    vocabularies it links to, as https://neuroschema.org/api-docs/#embed
    offers it for embedding.  Nothing is requested from neuroschema.org
    until a reader opens it; the link inside works without JavaScript.
    """
    # theme: the embed follows the reader's system colours unless told, and
    # this site is light whatever they are
    src = html.escape(f"{NEUROSCHEMA}embed/?only={node}&theme=light")
    return [f'{indent}<details class="neuroschema" '
            f'data-embed-src="{src}" '
            f'data-embed-title="{html.escape(name)} in the NeuroSchema ecosystem graph">',
            f'{indent}  <summary>NeuroSchema graph</summary>',
            f'{indent}  <p class="embed-more">What {html.escape(name)} links to among '
            'standards, archives and vocabularies, as '
            f'<a href="{NEUROSCHEMA}?focus={node}">NeuroSchema\'s ecosystem graph</a> '
            'has it.</p>',
            f'{indent}  <div class="embed-slot"></div>',
            f'{indent}</details>']


OBJECTIVE = "xyzrins:objectives/"


def project_objectives():
    """project pid -> the objectives it currently serves."""
    out = {}
    for f in sorted((RECORDS / "XYZProject").glob("*.yaml")):
        d = load_yaml(f)
        out[d["pid"]] = [i["object"] for i in d.get("influenced_by") or []
                         if str(i.get("object", "")).startswith(OBJECTIVE)
                         and not i.get("ended")]
    return out


def publication_objectives(d, by_project):
    """The objectives a publication serves: those it names itself, and
    those of the projects that produced it.  Only two name one directly;
    through their projects most do."""
    out = [i["object"] for i in d.get("influenced_by") or []
           if str(i.get("object", "")).startswith(OBJECTIVE)]
    for p in publication_projects(d):
        out += by_project.get(p, [])
    return list(dict.fromkeys(out))


def publications_summary(types):
    """["paper", "talk", "talk"] -> "3 publications (1 paper, 2 talks)".
    Of publication_label()s: an open preprint is counted as one."""
    n = len(types)
    parts = [f"{types.count(t)} {t}{'' if types.count(t) == 1 else 's'}"
             for t in TYPE_ORDER if t in types]
    return (f"{n} {'publication' if n == 1 else 'publications'}"
            + (f" ({', '.join(parts)})" if parts else ""))


def publication_projects(d):
    """The projects that produced it: its `generated_by` and its preprint's,
    less CON itself."""
    return list(dict.fromkeys(
        g["object"] for r in with_preprint(d) for g in r.get("generated_by") or []
        if str(g.get("object", "")).startswith("xyzrins:projects/")))


def publications_details(key, pid, types, indent, cls="publications"):
    """A closed "N publications (...)" list that publications.js fills when
    opened.

    key is the filter (project, person), pid the record it names and types
    the publication_label() of each of its publications.  The counts are
    known here; the entries are fetched only once someone opens it.  The
    link inside, above the entries, works without JavaScript too: to the
    publications page, filtered the same way.
    """
    slug = pid.rsplit("/", 1)[-1]
    return [f'{indent}<details class="{cls}" data-pub-filter="{key}={slug}">',
            f'{indent}  <summary>{publications_summary(types)}</summary>',
            # first, so that a long list need not be scrolled past to reach it
            f'{indent}  <p class="pub-more"><a href="/publications?{key}={slug}">'
            'Search and filter them on the publications page</a></p>',
            f'{indent}  <div class="pub-slot"></div>',
            f'{indent}</details>']


def write_page(markup, out, skipped):
    """Write a generated page, or refuse to.

    The table-of-contents extension parses the page with strict ElementTree
    and, on a parse error, returns the content UNCHANGED -- so one malformed
    tag in one record silently strips every anchor from the page while
    Pelican still exits 0.  Catch it here instead.
    """
    try:
        ET.fromstring("<root>"
                      + re.sub(r"<!DOCTYPE[^>]*>", "", markup)
                      + "</root>")
    except ET.ParseError as exc:
        print(f"REFUSING TO WRITE: the generated page is not well-formed "
              f"XML, which means the table-of-contents extension will "
              f"silently drop every anchor: {exc}", file=sys.stderr)
        return 2
    if out:
        pathlib.Path(out).write_text(markup)
        print(f"wrote {out}  ({len(markup.splitlines())} lines)")
    else:
        print(markup)
    return 2 if skipped else 0
