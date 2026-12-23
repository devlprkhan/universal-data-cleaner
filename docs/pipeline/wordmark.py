"""The footer wordmark.

The artwork lives in ``theme/wordmark.svg`` — rounded squares for the dusty left
letters handing over to a rounded monoline outline for the clean right letters.
It is inlined here rather than linked so the page's own CSS variables can tint
the ink and the mark follows the theme toggle. At rest it uses the theme's
``--border`` ink, matching the reference footer wordmark; hovering or focusing
it shifts the ink to its original muted teal, lights the dust dots in sequence,
sweeps a highlight beam across the ink, and draws in the outline strokes.
Reduced-motion users get the lit dots without the animation.

The source is a single inline SVG with no font or image dependencies.
"""

from __future__ import annotations

from pathlib import Path

SVG = Path(__file__).resolve().parent.parent / "theme" / "wordmark.svg"


def wordmark() -> str:
    """Return the footer wordmark as an inline SVG element."""
    return SVG.read_text(encoding="utf-8").strip()
