"""Quote verification tests (spec I2: "Every evidence quote MUST appear verbatim (whitespace-
and Unicode-normalised) in the stored snapshot text at the recorded offsets. Enforced at
insert."), written before the implementation (CLAUDE.md rule 3 names quote verification
explicitly).
"""

from __future__ import annotations

from scout.ledger.quote_check import normalize, verify_quote


def test_exact_match_at_offsets_passes() -> None:
    text = "Revenue was NGN 14bn in FY2025."
    quote = "Revenue was NGN 14bn"
    start = text.index(quote)
    assert verify_quote(text, quote, start, start + len(quote))


def test_mismatched_text_fails() -> None:
    text = "Revenue was NGN 14bn in FY2025."
    assert not verify_quote(text, "Revenue was NGN 20bn", 0, 21)


def test_wrong_offsets_fail_even_if_quote_appears_elsewhere() -> None:
    text = "As reported, revenue was NGN 14bn in FY2025."
    quote = "revenue was NGN 14bn"
    # correct offset would be text.index(quote); deliberately off by 5.
    wrong_start = text.index(quote) + 5
    assert not verify_quote(text, quote, wrong_start, wrong_start + len(quote))


def test_whitespace_run_normalization() -> None:
    text = "Revenue   was\n\nNGN 14bn."
    quote = "Revenue was NGN 14bn"
    assert verify_quote(text, quote, 0, len(text) - 1)


def test_curly_quotes_normalize_to_straight() -> None:
    text = "The company’s revenue “grew” significantly."
    quote = "The company's revenue \"grew\" significantly."
    assert verify_quote(text, quote, 0, len(text))


def test_em_dash_normalizes_consistently() -> None:
    text = "Revenue — up sharply — reached NGN 14bn."
    quote = "Revenue — up sharply — reached NGN 14bn."
    assert verify_quote(text, quote, 0, len(text))


def test_unicode_nfkc_normalization() -> None:
    # "ﬁ" (U+FB01, LATIN SMALL LIGATURE FI) NFKC-normalizes to "fi".
    text = "The proﬁt margin improved."
    quote = "The profit margin improved."
    assert verify_quote(text, quote, 0, len(text))


def test_case_is_not_normalized_away() -> None:
    text = "Revenue was NGN 14bn."
    quote = "revenue was ngn 14bn."
    assert not verify_quote(text, quote, 0, len(text))


def test_offsets_out_of_range_fail_gracefully() -> None:
    text = "short text"
    assert not verify_quote(text, "short text and more", 0, 999)


def test_negative_offsets_fail_gracefully() -> None:
    text = "short text"
    assert not verify_quote(text, "text", -5, 4)


def test_empty_quote_never_verifies() -> None:
    assert not verify_quote("some text here", "", 0, 0)


def test_normalize_is_idempotent() -> None:
    text = "Revenue   was’s “up”\n\nsharply."
    once = normalize(text)
    twice = normalize(once)
    assert once == twice
