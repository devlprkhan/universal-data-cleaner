"""The documentation website builds at the repository root, without V1."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "docs"))

import build  # noqa: E402  (after sys.path)


def test_site_builds_at_the_root(tmp_path: Path) -> None:
    out = tmp_path / "site"

    assert build.main(out=out) == 0

    assert (out / "index.html").is_file()
    assert (out / "quickstart" / "index.html").is_file()
    assert (out / "api" / "index.html").is_file()
    assert (out / "adr" / "index.html").is_file()
    assert not (out / "docs").exists()


def test_sidebar_groups_hide_individual_adrs(tmp_path: Path) -> None:
    out = tmp_path / "site"
    assert build.main(out=out) == 0

    home = (out / "index.html").read_text(encoding="utf-8")
    assert ">Guides</span>" in home
    assert "ADR 0001: hardening strategy" not in home

    # Pages kept out of the sidebar are still built and reachable from Decisions.
    assert (out / "adr" / "0001-production-hardening-strategy" / "index.html").is_file()


def test_pages_and_assets_use_root_paths(tmp_path: Path) -> None:
    out = tmp_path / "site"
    assert build.main(out=out) == 0

    home = (out / "index.html").read_text(encoding="utf-8")
    assert 'data-base=""' in home
    assert "Docs v1" not in home
    assert 'href="docs/' not in home
    assert (out / "assets" / "docs.css").is_file()
    assert (out / "assets" / "client.js").is_file()
    assert not (out / "assets" / "v2.css").exists()
    assert not (out / "assets" / "v2.js").exists()
    assert 'href="assets/docs.css?v=' in home
    assert 'src="assets/client.js?v=' in home
    assert (
        '<link rel="canonical" '
        'href="https://devlprkhan.github.io/universal-data-cleaner/"'
    ) in home

    search = (out / "assets" / "search-index.js").read_text(encoding="utf-8")
    assert '"href": "./"' in search
    assert '"href": "quickstart/"' in search
    assert '"href": "docs/' not in search

    sitemap = (out / "sitemap.xml").read_text(encoding="utf-8")
    assert (
        "<loc>https://devlprkhan.github.io/universal-data-cleaner/</loc>"
    ) in sitemap
    assert "/docs/" not in sitemap


def test_api_page_is_generated_from_the_package(tmp_path: Path) -> None:
    out = tmp_path / "site"
    assert build.main(out=out) == 0

    api = (out / "api" / "index.html").read_text(encoding="utf-8")
    assert 'id="data_cleaner.DataCleaner"' in api
    assert 'id="data_cleaner.DataCleaner.fit"' in api
    assert 'id="data_cleaner.read_csv_safe"' in api
    assert "doc-signature" in api
    assert "Unknown API object" not in api
    assert "Parameters:" in api


def test_footer_wordmark_is_inline_and_metadata_free(tmp_path: Path) -> None:
    out = tmp_path / "site"
    assert build.main(out=out) == 0

    home = (out / "index.html").read_text(encoding="utf-8")
    assert 'data-component="wordmark"' in home
    assert 'aria-label="universal-data-cleaner"' in home
    assert 'tabindex="0"' in home
    assert "var(--border,light-dark(#e0e0e0,#2e2e2e))" in home
    assert "prefers-reduced-motion" in home
    assert "c2pa" not in home
    assert "data:image" not in home


def test_v1_docs_are_retired() -> None:
    assert not (ROOT / "mkdocs.yml").exists()
    assert not (ROOT / "v2").exists()
