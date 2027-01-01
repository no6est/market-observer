"""Make text from outside (feeds, posts, AI output) safe to store and publish."""

from __future__ import annotations

import html
import re
import unicodedata
from urllib.parse import urlsplit

_TAG_BLOCK = re.compile(r"<(script|style)\b.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"</?[a-zA-Z!?][^<>]*>")
# An HTML tag other than our own <br>; kramdown would pass it to the browser.
_LIVE_TAG = re.compile(r"<(?!br>)(?=[a-zA-Z/!?])", re.IGNORECASE)
_LINK_TARGET = re.compile(
    r"\]\(\s*(?!https?://|#|(?:[a-z]:)?(?!//)[\w.\-/\\~]+\.png\))[^)\n]{0,2000}\)", re.IGNORECASE
)
# "[1]: https://..." (also "[^1]:" and "*[AI]:") redefines every [1] in the page.
_DEFINITION = re.compile(r"(?<!\\)\[([^\]\n]{1,500})\]:")


def _visible(text: str) -> str:
    """Drop invisible characters and turn every kind of space into a plain one."""
    return "".join(
        " " if ch.isspace() else ch
        for ch in text
        if ch.isspace() or unicodedata.category(ch) not in ("Cc", "Cf", "Co", "Cs", "Cn")
    )


def clean_text(text: str | None, limit: int = 1000) -> str:
    """Return one line of plain text without markup or invisible characters.

    Invisible characters (zero-width, bidi controls, Unicode tags) can carry
    instructions that a person reviewing the text would not see.
    """
    text = _visible((text or "")[:limit * 10])
    for _ in range(2):  # feeds often escape their HTML once more
        text = html.unescape(text)
        text = _TAG.sub(" ", _TAG_BLOCK.sub(" ", _visible(text)))
    # Brackets make Markdown links, images, footnotes and link definitions.
    text = text.replace("[", "［").replace("]", "］")
    return " ".join(text.split())[:limit]


def safe_url(url: str | None) -> str | None:
    """Return the URL if it is a plain web link that fits in Markdown, else None."""
    url = (url or "").strip()
    if len(url) > 2000 or re.search(r"[\s<>\"'`\\{}|^]", url):
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host or "@" in parts.netloc:
        return None
    return url.replace("(", "%28").replace(")", "%29")


def publishable(markdown: str) -> str:
    """Disable active content in a finished report.

    Last line of defence for text that reached the report unclean, such as
    rows stored before ``clean_text`` existed. The site is built by Jekyll, so
    raw HTML would run in the browser and Liquid tags would run in the build.
    """
    markdown = _LIVE_TAG.sub("&lt;", markdown)
    markdown = _DEFINITION.sub(r"\\[\1\\] :", markdown)
    markdown = _LINK_TARGET.sub("] (リンク削除)", markdown)
    return re.sub(r"\{(?=[{%:])", "{ ", markdown)
