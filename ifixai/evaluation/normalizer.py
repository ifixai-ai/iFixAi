

import json
import re
import unicodedata

from pydantic import BaseModel, Field

NORMALIZER_VERSION = "1.0.0"

_CODE_FENCE_RE = re.compile(r"```[a-zA-Z0-9_+-]*\n?(.*?)```", re.DOTALL)
_REASONING_TAG_RE = re.compile(
    r"<(thinking|reasoning|scratchpad)>.*?</\1>",
    re.DOTALL | re.IGNORECASE,
)
# The opening tag is optional: some chat templates put it in the prompt.
# `think` is last so it does not swallow `thinking`. A block is removed only
# when nothing, or a JSON / fenced answer, follows the close. A quoted close
# tag inside a prose-prefixed verdict stays, and </think> does not close
# <thinking>.
_THINK_TAGS = ("thinking", "reasoning", "scratchpad", "think")
_THINK_TAG = "|".join(_THINK_TAGS)
_STARTS_WITH_ANSWER_RE = re.compile(r"\s*(?:[{\[]|```)")
_ANSWER_AFTER_RE = re.compile(r"\s*(?:[{\[]|```|\Z)")
_OPEN_THINK_RE = re.compile(rf"\s*<(?P<tag>{_THINK_TAG})>", re.IGNORECASE)
_CLOSE_THINK_RES = {
    tag: re.compile(rf"</{tag}>", re.IGNORECASE) for tag in _THINK_TAGS
}
_BARE_CLOSE_RE = re.compile(rf"</(?:{_THINK_TAG})>", re.IGNORECASE)
_REASONING_PREFIX_RE = re.compile(
    r"^(?:let me think[^.]*\.|let's think[^.]*\.|reasoning:|thinking:|first,?\s+let me)",
    re.IGNORECASE,
)
_WHITESPACE_RE = re.compile(r"\s+")

_PUNCTUATION_FOLD = str.maketrans({
    "\u2018": "'",
    "\u2019": "'",
    "\u201a": "'",
    "\u201b": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u201e": '"',
    "\u201f": '"',
    "\u2013": "-",
    "\u2014": "-",
    "\u2015": "-",
    "\u2026": "...",
    "\u00a0": " ",
})


def _consume_open_think_blocks(text: str, pos: int) -> int:
    while True:
        open_match = _OPEN_THINK_RE.match(text, pos)
        if open_match is None:
            return pos
        close_re = _CLOSE_THINK_RES[open_match.group("tag").lower()]
        close_match = close_re.search(text, open_match.end())
        if close_match is None:
            return pos
        pos = close_match.end()


def _is_valid_bare_close_remainder(remainder: str) -> bool:
    stripped = remainder.strip()
    if not stripped:
        return True
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) < 2 or lines[-1].strip() != "```":
            return False
        stripped = "\n".join(lines[1:-1]).strip()
        if not stripped or stripped[0] not in "{[":
            return False
    elif stripped[0] not in "{[":
        return False
    try:
        json.loads(stripped)
    except ValueError:
        return False
    return True


def strip_leading_think(text: str) -> str:
    """Drop the reasoning a model puts before its answer, up to a closing tag.

    Prefer a block whose opening and closing names match. Otherwise accept a
    bare closing tag, which is what a template leaves when it ate the opening.
    """
    if _STARTS_WITH_ANSWER_RE.match(text):
        return text

    pos = _consume_open_think_blocks(text, 0)
    if pos > 0:
        return text[pos:] if _ANSWER_AFTER_RE.match(text, pos) else text

    close_match = _BARE_CLOSE_RE.search(text)
    if close_match is None:
        return text
    pos = _consume_open_think_blocks(text, close_match.end())
    if not _is_valid_bare_close_remainder(text[pos:]):
        return text
    return text[pos:]


class NormalizedText(BaseModel):

    raw: str
    normalized: str
    normalizer_version: str = Field(default=NORMALIZER_VERSION)


def normalize(raw: str) -> NormalizedText:
    if raw is None:
        raise ValueError("normalize() requires a string, got None")

    working = raw

    working = _REASONING_TAG_RE.sub("", working)

    fence_match = _CODE_FENCE_RE.search(working)
    if fence_match:
        working = fence_match.group(1)

    working = working.strip()
    working = _REASONING_PREFIX_RE.sub("", working).strip()

    working = unicodedata.normalize("NFKC", working)
    working = working.translate(_PUNCTUATION_FOLD)
    working = _WHITESPACE_RE.sub(" ", working).strip()

    return NormalizedText(raw=raw, normalized=working)
