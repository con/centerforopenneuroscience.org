#!/usr/bin/env python3
"""Render content/pages/support.html from con-site-specific's records.

The page used to show one logo per funder, each linking to a single award.
The store knows every grant, its funder (the `marcrel:fnd` attribution), its
period and the projects it funds (the projects' `influenced_by` with the
`FRAPO:Funding` role), so each funder now gets the list of its grants.

The Center for Cognitive Neuroscience is institutional support, not a grant,
and has no record; its block, in the same markup as a funder's, is section
copy in content/section-intros.yaml.
"""
import argparse
import html
import os
import sys

from conrecords import INTROS, RECORDS, load_yaml, one, write_page
from render_whoweare import page_anchors

FUNDER = "marcrel:fnd"
FUNDING = "FRAPO:Funding"
# the funders' logos already in the theme; a funder without one gets its name
LOGOS = {"ror:01cwqze88": "/theme/img/3rd/nih-logo.png",
         "ror:021nxhr62": "/theme/img/3rd/nsf-logo.gif"}
# which section of the page a funder belongs in; the records do not say.
# "Federal" is any country's: NIH and NSF, and Germany's BMBF.
SECTOR = {"ror:01cwqze88": "Federal", "ror:021nxhr62": "Federal",
          "ror:04pz7b180": "Federal",
          "xyzrins:organizations/meta": "Corporate",
          "ror:05ghs6f64": "Non-profit"}
# A funder the store names but SECTOR does not yet know goes under OTHER, and
# is reported (as a warning annotation in GitHub Actions) without failing: a
# new grant in the store must not stop the daily update (scripts/store-update).
# Its pull request then shows the grant under "Other", and
# test_support_is_in_sections_with_a_sidebar fails there until SECTOR names
# the funder.
OTHER = "Other"
SECTIONS = ["Institutional", "Federal", "Corporate", "Non-profit", OTHER]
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


def render():
    funders = {}
    for f in sorted((RECORDS / "XYZOrganization").glob("*.yaml")):
        d = load_yaml(f)
        funders[d["pid"]] = d
    grants, skipped, unsorted = {}, [], set()
    for f in sorted((RECORDS / "XYZGrant").glob("*.yaml")):
        g = load_yaml(f)
        named = [a["object"] for a in g.get("attributed_to") or []
                 if FUNDER in (a.get("roles") or [])]
        # a grant is listed once, under the first of its funders with a record
        who = [pid for pid in named if pid in funders]
        if not who:
            skipped.append((f.stem, f"no known funder ({named})"))
            continue
        if who[0] not in SECTOR:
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
    def sector(pid):
        return SECTOR.get(pid, OTHER)

    order = sorted(grants, key=lambda p: (SECTIONS.index(sector(p)), -len(grants[p]), p))
    section = "Institutional"
    for pid in order:
        if sector(pid) != section:
            section = sector(pid)
            out.append(f'\t<h1>{section}</h1>')
        d = funders[pid]
        name = d.get("name") or d.get("display_label")
        logo = LOGOS.get(pid)
        # every funder's heading is the same: a logo of one height, then the name
        head = ((f'<img src="{logo}" alt="" />' if logo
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
        print(f"{lead}funder {pid} is in no section of SECTOR in "
              f"scripts/render_support.py; listed under {OTHER!r}", file=sys.stderr)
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
