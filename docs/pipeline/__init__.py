"""The docs build pipeline: one module per step of the docs build.

``frontmatter`` parses page metadata, ``render`` turns Markdown into article
HTML, ``code`` builds code frames, ``api`` generates the API reference,
``shell`` assembles the page document, ``search`` writes the search index,
``extras`` writes Markdown twins and side artefacts, ``snippets`` inlines
repository files, and ``checks`` validates the built output.
"""
