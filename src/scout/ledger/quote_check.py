"""Verbatim quote verification (spec I2, §10.3 step 3): "Every evidence quote MUST appear
verbatim (whitespace- and Unicode-normalised) in the stored snapshot text at the recorded
offsets. Enforced at insert."

Pure functions, no I/O — the ledger service (``ledger/service.py``) calls :func:`verify_quote`
at insert time and rejects evidence that fails it; it never retries or discards silently (that
retry-then-discard behaviour belongs to the M3 extraction pipeline that will call this).

Offsets are interpreted as relative to the *chunk's own* text (``source_chunks.text``), not the
full snapshot text — the natural reading given ``claim_evidence`` carries both ``chunk_id`` and
``quote_start``/``quote_end``, and the only text this module ever normalizes and compares is one
chunk's ``text`` field. This is stated explicitly because spec §19's schema does not pin it down
one way or the other; documented in docs/milestones/M1.md.
"""

from __future__ import annotations

import re
import unicodedata

_QUOTE_DASH_MAP = {
    "‘": "'",  # left single quote
    "’": "'",  # right single quote / apostrophe
    "“": '"',  # left double quote
    "”": '"',  # right double quote
    "–": "-",  # en dash
    "—": "-",  # em dash
    "−": "-",  # minus sign
}
_QUOTE_DASH_TABLE = str.maketrans(_QUOTE_DASH_MAP)
_WHITESPACE_RE = re.compile(r"\s+")


def normalize(text: str) -> str:
    """Unicode NFKC, straighten curly quotes/dashes, collapse whitespace runs, strip ends."""
    text = unicodedata.normalize("NFKC", text)
    text = text.translate(_QUOTE_DASH_TABLE)
    text = _WHITESPACE_RE.sub(" ", text)
    return text.strip()


def verify_quote(chunk_text: str, quote: str, quote_start: int, quote_end: int) -> bool:
    """Does ``quote`` appear verbatim (after normalization) in ``chunk_text`` at the given
    offsets? Any out-of-range, negative, or empty input fails closed (returns False) rather
    than raising — a malformed offset is exactly the kind of thing this check exists to catch.
    """
    if not quote:
        return False
    if quote_start < 0 or quote_end < 0 or quote_start >= quote_end:
        return False
    if quote_end > len(chunk_text):
        return False
    slice_ = chunk_text[quote_start:quote_end]
    return normalize(slice_) == normalize(quote)
