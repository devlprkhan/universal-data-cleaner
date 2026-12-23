# Documentation website

The source of the documentation site at
<https://devlprkhan.github.io/universal-data-cleaner/>. It is a small static
generator: Markdown in `content/`, a Python pipeline, and a hand-written theme.
The layout and rules are documented in **[`STYLEGUIDE.md`](STYLEGUIDE.md)**.

```bash
uv run python docs/dev.py             # rebuild on change + serve at localhost:8000
uv run python docs/build.py           # build site/ once
```

`dev.py` watches `content/`, `styles/`, `client.js`, `theme/`, `pipeline/`,
`nav.py` and `build.py`, rebuilds on every save, serves the built site at
<http://localhost:8000/>, and reloads the page after a rebuild. CI runs
`docs/build.py` and publishes `site/` to GitHub Pages.

## Layout

```
docs/
  STYLEGUIDE.md          the rules and the measured numbers
  nav.py                 the nav manifest: sidebar order, pager, search, llms/sitemap
  dev.py                 rebuild on change + local server with live reload
  content/               the pages (a file's path is its URL; bodies start at ##)
  styles/
    docs.css             tokens → shell → components → responsive
  client.js              theme, copy, menus, Contents spy, ⌘K search
  theme/
    logo.svg favicon.svg the mark and its favicon
    wordmark.svg         the inline footer wordmark
  pipeline/
    frontmatter.py       title / description / noindex / tableOfContents
    render.py            headings + ids, components, tables, tabs, links
    code.py              fenced code → frame variants (terminal, diff, tree, titled)
    api.py               the generated API page (no Markdown twin)
    shell.py             the page shell (the docs layout's HTML)
    search.py            the search index
    extras.py            Markdown twins, llms.txt, sitemap.xml
    snippets.py          --8<-- "CHANGELOG.md" includes
    checks.py            link, fragment, asset-prefix, reserved-name and budget checks
  tools/
    audit.html           the measurement page every number in the style guide came from
  site/                  generated output (gitignored, at the repository root)
```

## How the build works

**Content.** Pages are Markdown files under `content/`; a file's path is its URL
(`content/adr/index.md` → `/adr/`). The body starts at `##`: the `<h1>` and
`<title>` come from frontmatter. Frontmatter has four keys — `title` (required),
`description`, `noindex` (adds `robots noindex` and drops the page from search)
and `tableOfContents` (`false` empties the Contents rail). Internal links are
docs-root-relative (`/quickstart/`) and resolved for the page's depth at build.
Pages use GFM tables, fenced code, lists, blockquotes, smart punctuation,
`<Callout>`, `<Card>`, `<CardGroup>`, `<CodeBlock>`, `=== "label"` code tabs and
`--8<-- "FILE"` snippets; see `STYLEGUIDE.md` for how each component and fence
is rendered and what its Copy button keeps.

**Navigation.** `nav.py` is the single source of truth for the sidebar order,
the previous/next pager, the search index order, `llms.txt` and `sitemap.xml`. A
page with `sidebar=False` is still built, searched, sitemapped and linked from
its index, but stays out of the rail.

**Build.** `docs/build.py` parses frontmatter, resolves snippets, and renders
each body with `pipeline/render.py`: GitHub-style heading ids and the h2/h3
Contents list, heading-link anchors, code frames (Pygments highlighting from
`pipeline/code.py`), responsive table wrappers, components, tabs, link
resolution and smart punctuation. The API page is generated from the package
docstrings by `pipeline/api.py` and has no Markdown twin. `pipeline/shell.py`
assembles the document — head, pre-paint theme script, topbar, three-column
frame, article footer, site footer, search dialog and the one module script —
and `pipeline/search.py` writes the search records to `assets/search-index.js`.
`pipeline/extras.py` writes `llms.txt`, `sitemap.xml` and the Markdown twins.
The header lockup beside the logo reads `data_cleaner.__version__` and links to the
changelog.
Assets (`styles/docs.css`, `client.js`, `theme/logo.svg` and
`theme/favicon.svg`) are copied into `assets/`; `build_id()` adds a `?v=`
cache-buster that changes when the stylesheet or script changes. The footer
wordmark is inlined from `theme/wordmark.svg` by `pipeline/wordmark.py`.

**Client.** `client.js` is framework-free and handles only islands: the theme
cycle (persisted in `localStorage` under `udc-theme`; the shell applies it
before paint so pages never flash), copy buttons and Markdown copy, code tabs,
section and contents menus, the Contents scroll-spy, and ⌘K search over the
build-time index. Everything it wires up is keyed on data attributes rendered by
the shell.

**Checks.** The build fails on a broken link, a missing `#fragment`, a reserved
page name (`assets`, `llms.txt`, `sitemap.xml`, `favicon.svg`, `pagefind`,
`_build`), any `href`/`src` that loads from outside the built site, or an asset
over budget: `client.js` ≤ 8 KiB gzipped and `docs.css` ≤ 30 KiB gzipped.

## Measuring it, not squinting at it

`tools/audit.html` loads a built page in an iframe and prints a pass/fail line for
every layout invariant: the content line, the 30px nav pitch, the bracket cell,
the rail's gutter and pipe, the prose measure, the code frame's header, the
table's grid, the footer links in the sidebar, and that syntax highlighting
actually has more than one ink.

```
http://localhost:8000/tools/audit.html?page=/quickstart/
http://localhost:8000/tools/audit.html?page=/leak-safe-workflow/&theme=dark
```

Query parameters: `page` (path under the server), `w` (viewport width), `theme`.

## Adding a page

1. Add the Markdown file under `content/` (a folder landing page is
   `content/<folder>/index.md`).
2. Add an `Item` to the `DOCS` section in `nav.py`; the path is the URL.
3. Run `uv run python docs/build.py` and commit the source changes. The build
   checks links, fragments, asset paths, reserved names, and size budgets.

The API page is generated from the package docstrings by `pipeline/api.py`, so
public names appear there automatically; edit `content/api.md` only for the
surrounding prose.
