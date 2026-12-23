# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This is the Center for Open Neuroscience (CON) website - a static site built with Pelican (Python static site generator). The site showcases neuroscience-related projects and team information at https://centerforopenneuroscience.org.

## Common Development Commands

### Build and Development

```bash
# Generate the website
make html

# Start development server with auto-reload (runs on http://localhost:8000)
make devserver

# Stop development server
make stopserver

# Clean generated files
make clean

# Generate using production settings
make publish
```

### Deployment

`.github/workflows/deploy.yaml` builds `master` on every push
(`scripts/build-site`, i.e. `make publish`) and publishes it at the root of
the `gh-pages` branch, which GitHub Pages serves at the domain in
`content/CNAME`.  PR previews (`gh-pages-preview.yaml`, also
`scripts/build-site`) live on the same branch under `pr-preview/pr-<N>/`;
the deploy leaves that folder alone and removes whatever else a build no
longer produces.

`make rsync_upload` (via SSH to the old host) still works, but is not
needed once DNS points to GitHub Pages.

### Quality Assurance

```bash
# Run link checker locally (requires linkchecker installed)
make html && make serve &
linkchecker --check-extern -f .linkcheckerrc -t 1 http://localhost:8000
```

## Architecture and Code Structure

### Directory Layout

- `content/pages/` - HTML content files for website pages
- `theme/` - Custom theme based on buddycloud.com design
  - `templates/` - Jinja2 templates
  - `sass/` - SCSS source files
  - `static/` - Static assets (images, CSS, JS)
- `output/` - Generated static site (do not edit directly)
- `jinjaext/` - Custom Jinja extensions for table of contents
- `mdext/` - Custom Markdown extensions
- `plugins/` - Pelican plugins (the search index)

### Key Technologies

- **Pelican** - Static site generator
- **Jinja2** - Template engine
- **SCSS/Compass** - CSS preprocessing
- **Git Annex** - Large file management for assets

### Custom Extensions

1. **Table of Contents Generator** (`jinjaext/table_of_contents.py`)
   - Automatically generates navigation from page headings
   - Used via Jinja filters: `extract_toc_info`, `create_toc`, `add_toc_hooks`

2. **Markdown Extensions** (`mdext/`)
   - `fix_code_blocks.py` - Code block processing
   - Used for the projects page rendering

3. **Graph** (`/explore/`, and a graph per person on `/whoweare` and per project on `/projects`)
   - `scripts/render_graph.py` (logic in `scripts/congraph.py`) writes
     `content/graph/graph.json`, CON's graph, from the record store. It is
     part of `make project`; do not edit the JSON by hand.
   - Other sites' graphs (`content/graph-sources.yaml`) are NOT built in:
     the browser loads each from its own site and joins it with ours.
     `content/graph/<site>.json` is a saved copy used only when that site
     is unreachable; `make fetch-graphs` refreshes it.
   - Which of their nodes is the same thing as ours is decided by keys
     (shared pid or local path, ORCID/DOI/ROR, a publication's title, and
     `exact_mappings` in the con-site-specific record). The rules are
     documented in `scripts/congraph.py` and implemented twice, there and
     in `con-graph.js`; a browser test keeps the two in step.
     `scripts/render_graph.py --report` lists what joins.
   - A node is a dot in its type's colour carrying the type's mark
     (`theme/static/img/graph/<type>.svg`); a ring tells its source.
   - `theme/static/js/con-graph.js` is the only renderer: any element with
     `data-con-graph` (plus `data-root`, `data-depth`, `data-sources`,
     `data-controls`) becomes a graph. Its libraries are bundled in
     `theme/static/vendor/con-graph/` (`make graph-vendor`, see
     `theme/graph-vendor/README.md`).
   - A project whose record carries a `neuroschema:<id>` identifier also
     gets a closed "NeuroSchema graph": NeuroSchema's own embeddable view
     of that node (`conrecords.neuroschema_details`), put in a frame by
     `theme/static/js/con-embed.js` only when a reader opens it.

4. **Search** (the magnifier in the navbar)
   - `plugins/con_search.py`, a Pelican plugin (standard library only),
     reads the built pages back on every build and writes
     `output/search.json`: one entry per heading that has an id, and one
     per publication (from `publications.json`).  An entry's kind (person,
     project...) is the type of the graph node linking to that heading.
   - `theme/static/js/con-search.js` fills `#con-search` (`base.html`) from
     it with MiniSearch (`theme/static/vendor/minisearch/`); both are
     fetched when the box is first opened, and the search runs in the
     browser.
   - What must not be found is marked `data-search-ignore` in `base.html`
     or listed in `EXCLUDE` in the plugin.  Ranking and typo tolerance are
     the `searchOptions` in `con-search.js`.

### Development Workflow

1. Content is written as HTML files in `content/pages/`
2. Templates in `theme/templates/` control page layout
3. SCSS files in `theme/sass/` compile to CSS
4. Running `make devserver` watches for changes and auto-rebuilds

### CI/CD Pipeline

- `deploy.yaml` publishes master to gh-pages (see Deployment).
- GitHub Actions runs link checking on:
  - Pull requests to master
  - Weekly schedule (Sundays 00:00 UTC)
- Workflow defined in `.github/workflows/check-links.yaml`
- Link checker configuration in `.linkcheckerrc` (ignores ResearchGate, Scholar, etc.)
- `.github/workflows/store-update.yaml` runs `scripts/store-update` daily:
  when the store's branch is ahead of the pinned commit it advances the
  submodule, re-renders (`make run-project`) and opens or updates one pull
  request from `store-update/main`, described by
  `scripts/site_update_report.py`.  It needs the secret `STORE_UPDATE_TOKEN`.
  A logo such an update adds gets the URLs of the store's copy registered
  (`scripts/register_store_urls.py`) on `store-update/git-annex`, folded into
  `git-annex` on merge.
- Workflows fetch annexed content with `scripts/annex-get`.

### Important Notes

- Assets managed with git-annex - run `git annex get *` to fetch large files
- Custom theme licensed under Apache 2.0 (from buddycloud.com)
- New content licensed under CC BY 3.0
- Production is the root of the `gh-pages` branch (see Deployment); the old
  host's `/srv/centerforopenneuroscience.org/www` is what `make rsync_upload` targets
