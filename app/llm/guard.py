"""Checks on AI text before it may appear in a public report.

The prompt asks the model to behave; these checks do not rely on it. Text that
fails is discarded and the deterministic template is used instead.
"""

from __future__ import annotations

import re

_MARKUP = re.compile(r"https?://|www\.|<[a-zA-Z/!]|\]\(|```|\{\{|\{%", re.IGNORECASE)
_ADVICE = re.compile(
    r"買うべき|売るべき|買い推奨|売り推奨|購入を(?:お)?(?:勧|薦|すす)め|売却を(?:お)?(?:勧|薦|すす)め"
    r"|投資すべき|買い時|売り時|目標株価は"
)
_CITATION = re.compile(r"\[([\d,、\s]+)\]")
_NO_CAUSE = re.compile(r"見つか[らり]|見当た[らり]|見つけられ|確認でき|特定でき|特定されて(?:い)?ない|断定(?:は)?でき|不明")
_MAX_CHARS = 600


def has_markup(text: str) -> bool:
    """Return True for links, HTML, code or template syntax; none is ever asked for."""
    return bool(_MARKUP.search(text))


def citation_numbers(text: str) -> set[int]:
    """Return n for every [n] or [n, m] in the text."""
    return {int(n) for group in _CITATION.findall(text) for n in re.findall(r"\d+", group)}


def _decimals(text: str) -> list[tuple[float, int]]:
    """Return (value, number of decimals) for each figure written with decimals."""
    return [
        (float(whole.replace(",", "") + "." + frac), len(frac))
        for whole, frac in re.findall(r"(\d[\d,]*)\.(\d+)", text)
    ]


def explanation_problem(text: str, material: str, source_count: int) -> str | None:
    """Return why an explanation must not be published, or None if it may be.

    Args:
        text: Model output.
        material: Everything the model was given as data.
        source_count: Number of numbered sources in the material.
    """
    if len(text) > _MAX_CHARS:
        return "too long"
    if has_markup(text):
        return "contains markup"
    if _ADVICE.search(text):
        return "gives investment advice"
    cited = citation_numbers(text)
    if any(not 1 <= n <= source_count for n in cited):
        return "cites a source that does not exist"
    if not cited and not _NO_CAUSE.search(text):
        return "explains without citing a source"
    known = [value for value, _ in _decimals(material)]
    known += [float(n) for n in re.findall(r"\d+", material.replace(",", ""))]
    for value, places in _decimals(_CITATION.sub("", text)):
        # Rounding a given figure is fine; a new figure is not.
        if not any(abs(value - k) <= 0.5 * 10 ** -places + 1e-9 for k in known):
            return f"contains a figure that was not given ({value})"
    return None
