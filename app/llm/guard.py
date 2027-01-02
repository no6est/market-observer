"""Checks on AI text before it may appear in a public report.

The prompt asks the model to behave; these checks do not rely on it. Text that
fails is discarded and the deterministic template is used instead.
"""

from __future__ import annotations

import re
import unicodedata

_MARKUP = re.compile(r"https?://|www\.|<[a-zA-Z/!]|\]\(|```|\{\{|\{%", re.IGNORECASE)
_ADVICE = re.compile(
    r"買うべき|売るべき|買い推奨|売り推奨|購入を(?:お)?(?:勧|薦|すす)め|売却を(?:お)?(?:勧|薦|すす)め"
    r"|投資すべき|買い時|売り時|目標株価は|買いましょう|売りましょう"
    r"|(?:購入|売却|投資)して(?:ください|おきましょう)|(?:購入|売却|投資)しましょう"
)
_CITATION = re.compile(r"\[([\d,、\s]+)\]")
_MOVE = re.compile(r"(\d+\.\d+)[%％]\s*(?:の|と|も|ほど)?(?:大幅な?|大きく|急)?(上昇|値上がり|高|下落|値下がり|安)")
_MAX_CHARS = 600
_UNITS = {"": 1, "万": 10 ** 4, "億": 10 ** 8}


def unpublishable(text: str) -> str | None:
    """Return why no AI text like this may be published, or None.

    Applies to every text; links, HTML, code and advice are never asked for.
    """
    if _MARKUP.search(text):
        return "contains markup"
    return "gives investment advice" if _ADVICE.search(text) else None


def normalize_citations(text: str) -> str:
    """Write ［1］ and 【1】 as [1], so that no citation goes unnoticed."""
    return re.sub(r"[［【\[]\s*([\d０-９,、，\s]+?)\s*[］】\]]",
                  lambda m: f"[{unicodedata.normalize('NFKC', m[1])}]", text)


def citation_numbers(text: str) -> set[int]:
    """Return n for every [n] or [n, m] in the text."""
    return {int(n) for group in _CITATION.findall(text) for n in re.findall(r"\d+", group)}


def _decimals(text: str) -> list[tuple[float, float]]:
    """Return (value, rounding tolerance) for each figure written with decimals."""
    return [
        (float(whole.replace(",", "") + "." + frac) * _UNITS[unit],
         0.5 * 10 ** -len(frac) * _UNITS[unit] + 1e-9)
        for whole, frac, unit in re.findall(r"(\d[\d,]*)\.(\d+)\s*([万億]?)", text)
    ]


def explanation_problem(
    text: str, material: str, source_count: int, finding: str = ""
) -> str | None:
    """Return why an explanation must not be published, or None if it may be.

    Args:
        text: Model output.
        material: Everything the model was given as data.
        source_count: Number of numbered sources in the material.
        finding: The detected move, e.g. "-5.71%", to check its direction.
    """
    if len(text) > _MAX_CHARS:
        return "too long"
    if problem := unpublishable(text):
        return problem
    cited = citation_numbers(text)
    if any(not 1 <= n <= source_count for n in cited):
        return "cites a source that does not exist"
    if not cited:
        return "explains without citing a source"
    known = [value for value, _ in _decimals(material)]
    known += [float(n) for n in re.findall(r"\d+", material.replace(",", ""))]
    for value, tolerance in _decimals(_CITATION.sub("", text)):
        # Rounding a given figure is fine; a new figure is not.
        if not any(abs(value - k) <= tolerance for k in known):
            return f"contains a figure that was not given ({value})"
    move = re.search(r"([+-]?)(\d+\.?\d*)%", finding)
    for figure, word in _MOVE.findall(text):
        tolerance = 0.5 * 10 ** -len(figure.split(".")[1]) + 1e-9
        if (
            move and abs(float(move[2]) - float(figure)) <= tolerance
            and (move[1] == "-") != (word in ("下落", "安", "値下がり"))
        ):
            return "reverses the direction of the move"
    return None
