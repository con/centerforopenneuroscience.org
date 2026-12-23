#!/usr/bin/env python3
"""Render content/pages/support.html from con-site-specific's records.

The page used to show one logo per funder, each linking to a single award.
The store knows every grant, its funder (the `marcrel:fnd` attribution), its
period and the projects it funds (the projects' `influenced_by` with the
`FRAPO:Funding` role), so each funder now gets the list of its grants.

Only CON's own support is listed: a grant attributed, in any role but the
funder's, to a CON member or to CON itself.  The store also records grants
that fund a project from someone else's side -- BMBF's awards to Michael
Hanke for DataLad's German half -- and those are not support for the center.

The Center for Cognitive Neuroscience is institutional support, not a grant,
and has no record; its block, in the same markup as a funder's, is section
copy in content/section-intros.yaml.
"""
import argparse
import html
import os
import sys

from conrecords import (INTROS, RECORDS, STORE_ROOT, attrs, load_yaml, members, one,
                        write_page)
from render_whoweare import page_anchors

FUNDER = "marcrel:fnd"
CON = "ror:04tfhh831"
FUNDING = "FRAPO:Funding"
# Which section of the page a funder belongs in follows from what kind of
# organization its record says it is: `dcterms:type`, in ROR's vocabulary (the
# store's docs/metadata-curation.md, "What kind of organization").  The first
# line that names one of a funder's types decides; `funder` itself says
# nothing.  "Federal" is any country's government.
TYPE_SECTION = [("government", "Federal"),
                ("company", "Corporate"),
                ("nonprofit", "Non-profit"),
                ("healthcare", "Non-profit"),
                ("education", "Non-profit")]
# A funder whose record has none of those types goes under OTHER, and is
# reported (as a warning annotation in GitHub Actions) without failing: a new
# grant in the store must not stop the daily update (scripts/store-update).
# Its pull request then shows the grant under "Other", and
# test_support_is_in_sections_with_a_sidebar fails there until the store
# says what the funder is.
OTHER = "Other"
SECTIONS = ["Institutional", *dict.fromkeys(s for _, s in TYPE_SECTION), OTHER]
# an award page that the identifier alone determines
AWARD_URL = {"ror:021nxhr62": "https://www.nsf.gov/awardsearch/showAward?AWD_ID={}"}


def funded_projects(anchors):
    """grant pid -> [(label, href or None), ...].

    Instruments (ReproIn, datalad-container, ...) name their funding the same
    way projects do, so they are listed alongside them.
    """
    out = {}
    for f in sorted([*(RECORDS / "XYZProject").glob("*.yaml"),
                     *(RECORDS / "XYZInstrument").glob("*.yaml")]):
        d = load_yaml(f)
        label = (d.get("short_name") or d.get("display_label") or d.get("title")
                 or d.get("name") or f.stem)
        href = anchors.get(d["pid"]) or one(d, "foaf:homepage")
        for inf in d.get("influenced_by") or []:
            if FUNDING in (inf.get("roles") or []):
                out.setdefault(inf["object"], []).append((label, href))
    return {k: sorted(v, key=lambda r: r[0].lower()) for k, v in out.items()}


def period(g):
    start = ((g.get("generated_by") or {}).get("at_time") or "")[:4]
    end = ((g.get("invalidated_by") or {}).get("at_time") or "")[:4]
    return f"{start}&#8211;{end}" if start and end else start


def link(label, href):
    label = html.escape(label)
    return f'<a href="{html.escape(href)}">{label}</a>' if href else label


def link_html(inner, href):
    """Like link(), for markup that is already escaped."""
    return f'<a href="{html.escape(href)}">{inner}</a>' if href else inner


def sector(d):
    """The page section of the organization with record d."""
    types = attrs(d, "dcterms:type")
    return next((s for t, s in TYPE_SECTION if t in types), OTHER)


def logo(slug):
    """Theme path of an organization's logo, or None: the store's
    content/organizations/<slug>/logo.*, which sync_assets_to_theme.py copies."""
    found = sorted((STORE_ROOT / "content/organizations" / slug).glob("logo.*"))
    return f"/theme/img/organizations/{slug}/{found[0].name}" if found else None


def render():
    funders, slugs = {}, {}
    for f in sorted((RECORDS / "XYZOrganization").glob("*.yaml")):
        d = load_yaml(f)
        funders[d["pid"]] = d
        slugs[d["pid"]] = f.stem
    grants, skipped, unsorted = {}, [], set()
    ours = members() | {CON}
    for f in sorted((RECORDS / "XYZGrant").glob("*.yaml")):
        g = load_yaml(f)
        # someone else's grant, however much it did for a project of ours
        to = [a["object"] for a in g.get("attributed_to") or []
              if FUNDER not in (a.get("roles") or [])]
        if not ours.intersection(to):
            # said, so that a grant of ours recorded without us is noticed
            print(f"NOTE {f.stem} is not listed: it names no CON member "
                  f"({', '.join(to) or 'nobody'})", file=sys.stderr)
            continue
        named = [a["object"] for a in g.get("attributed_to") or []
                 if FUNDER in (a.get("roles") or [])]
        # a grant is listed once, under the first of its funders with a record
        who = [pid for pid in named if pid in funders]
        if not who:
            skipped.append((f.stem, f"no known funder ({named})"))
            continue
        if sector(funders[who[0]]) == OTHER:
            unsorted.add(who[0])
        grants.setdefault(who[0], []).append(g)
    funds = funded_projects(page_anchors())
    intros = (load_yaml(INTROS) if INTROS.exists() else {}).get("support", {})

    out = ['<html>', '', '<head>', '    <title>Support</title>',
           '    <meta name="url" content="support" />',
           '    <meta name="save_as" content="support.html" />',
           '    <meta name="show_in_top_menu" content="true" />',
           '    <meta name="order" content="5" />',
           '    <meta name="top_menu_name" content="Support" />',
           '    <meta name="show_as_selected" content="support" />',
           # the sidebar lists the sections; a funder's heading is a link to
           # the funder, so it stays out of it
           '    <meta name="table_of_contents" content="true" />',
           '    <meta name="description" content="Our supporters" />',
           '    <meta name="author" content="CON" />',
           '    <!-- GENERATED from con-site-specific by scripts/render_support.py',
           '         Edit the records, not this file. -->',
           '</head>', '', '<body>', '  <section>',
           '\t<p>Support for the center and its projects is provided by</p>']
    out += ['\t<h1>Institutional</h1>']
    if intros.get("Institutional"):
        out.append(intros["Institutional"].rstrip())
    # by section; within one, the funder with the most grants first
    order = sorted(grants, key=lambda p: (SECTIONS.index(sector(funders[p])),
                                          -len(grants[p]), p))
    section = "Institutional"
    for pid in order:
        d = funders[pid]
        if sector(d) != section:
            section = sector(d)
            out.append(f'\t<h1>{section}</h1>')
        name = d.get("name") or d.get("display_label")
        img = logo(slugs[pid])
        # every funder's heading is the same: a logo of one height, then the name
        head = ((f'<img src="{html.escape(img)}" alt="" />' if img
                 else '<span class="no-logo"></span>')
                + f'<span>{html.escape(name)}</span>')
        out += ['\t<div class="funder">',
                f'\t  <h2 data-hidden-from-toc="true">'
                f'{link_html(head, one(d, "foaf:homepage"))}</h2>',
                '\t  <ul class="grants">']
        # newest first; an undated grant last
        for g in sorted(grants[pid], key=lambda g: ((g.get("generated_by") or {})
                                                    .get("at_time") or ""), reverse=True):
            ident = next((i["notation"] for i in g.get("identifiers") or []), None)
            url = one(g, "foaf:homepage") or (
                AWARD_URL[pid].format(ident) if ident and pid in AWARD_URL else None)
            bits = [f'<span class="grant-title">{link(g["title"], url)}</span>']
            meta = ", ".join(x for x in (html.escape(ident) if ident else None,
                                         period(g)) if x)
            if meta:
                bits.append(f'<span class="grant-meta">{meta}</span>')
            if funds.get(g["pid"]):
                bits.append('<span class="grant-projects">Funds: '
                            + ", ".join(link(*p) for p in funds[g["pid"]]) + '</span>')
            out.append('\t\t<li>' + ' '.join(bits) + '</li>')
        out += ['\t  </ul>', '\t</div>']
    out += ['  </section>', '</body>', '', '</html>']
    for pid in sorted(unsorted):
        # an annotation on the run where there is one, else a plain note
        lead = "::warning::" if os.environ.get("GITHUB_ACTIONS") else "NOTE "
        print(f"{lead}funder {pid} has no dcterms:type that TYPE_SECTION in "
              f"scripts/render_support.py knows; listed under {OTHER!r}",
              file=sys.stderr)
    return "\n".join(out) + "\n", skipped


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out")
    a = ap.parse_args()
    markup, skipped = render()
    for slug, why in skipped:
        print(f"SKIPPED {slug}: {why}", file=sys.stderr)
    return write_page(markup, a.out, skipped)


if __name__ == "__main__":
    sys.exit(main())
