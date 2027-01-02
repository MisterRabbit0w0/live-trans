"""LocalAgreement-2 streaming prefix stabilizer and edit-flicker metric.

Stabilizes live ASR hypotheses into a monotonically growing committed prefix
plus an unstable trailing suffix across Latin/Korean word boundaries,
CJK/Japanese character boundaries, and mixed code-switching.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Hanzi, Hiragana, Katakana, and CJK/fullwidth punctuation split per character
# without inter-character spaces. Korean Hangul (\uac00-\ud7af) uses genuine
# word spaces and therefore follows word-boundary tokenization.
_CJK_NO_SPACE_CLASS = (
    r"\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf"
    r"\u4e00-\u9fff\uf900-\ufaff\uff01-\uff60\uff66-\uff9f"
)
_CJK_CHAR_RE = re.compile(rf"^[{_CJK_NO_SPACE_CLASS}]$")
_TOKEN_RE = re.compile(rf"[{_CJK_NO_SPACE_CLASS}]|[^{_CJK_NO_SPACE_CLASS}\s]+")
_PUNCT_STRIP_RE = re.compile(r"^[\s.,!?;:'\"`~…·\-()\[\]{}]+|[\s.,!?;:'\"`~…·\-()\[\]{}]+$")


@dataclass(frozen=True)
class _Token:
    text: str
    is_cjk: bool
    space_before: bool


def _is_cjk_char(ch: str) -> bool:
    return bool(ch and _CJK_CHAR_RE.match(ch))


def _tokenize(text: str) -> list[_Token]:
    if not text:
        return []
    tokens: list[_Token] = []
    prev_end = 0
    for match in _TOKEN_RE.finditer(text):
        tok = match.group(0)
        start = match.start()
        space_before = bool(tokens) and start > prev_end and text[prev_end:start].strip() == ""
        tokens.append(
            _Token(
                text=tok,
                is_cjk=(len(tok) == 1 and _is_cjk_char(tok)),
                space_before=space_before,
            )
        )
        prev_end = match.end()
    return tokens


def _needs_space(prev: _Token, tok: _Token) -> bool:
    if prev.is_cjk and tok.is_cjk:
        return False
    if not prev.is_cjk and not tok.is_cjk:
        return True
    return tok.space_before


def _detokenize(tokens: list[_Token]) -> str:
    if not tokens:
        return ""
    out: list[str] = [tokens[0].text]
    prev = tokens[0]
    for tok in tokens[1:]:
        if _needs_space(prev, tok):
            out.append(" ")
        out.append(tok.text)
        prev = tok
    return "".join(out)


def _norm_token(text: str) -> str:
    stripped = _PUNCT_STRIP_RE.sub("", text).lower()
    return stripped or text.lower()


def _lcp_len(a: list[_Token], b: list[_Token]) -> int:
    limit = min(len(a), len(b))
    i = 0
    while i < limit and a[i].text == b[i].text:
        i += 1
    return i


def _align_committed_end(committed: list[_Token], tokens: list[_Token]) -> int | None:
    """Locate where ``committed`` ends within ``tokens`` despite minor prefix edits."""
    c_len = len(committed)
    if c_len == 0:
        return 0
    if len(tokens) >= c_len and all(committed[i].text == tokens[i].text for i in range(c_len)):
        return c_len
    if len(tokens) >= c_len and all(
        _norm_token(committed[i].text) == _norm_token(tokens[i].text)
        for i in range(c_len)
    ):
        return c_len

    # Suffix anchor search handles a single inserted/deleted token earlier in the prefix.
    max_k = min(c_len, 4, len(tokens))
    for k in range(max_k, 0, -1):
        if k == 1 and len(committed[-1].text) <= 1 and not committed[-1].is_cjk:
            continue
        anchor = [committed[c_len - k + j].text for j in range(k)]
        anchor_norm = [_norm_token(t) for t in anchor]
        expected = c_len - k
        lo = max(0, expected - 2)
        hi = min(len(tokens) - k, expected + 3)
        for pos in range(lo, hi + 1):
            window = [tokens[pos + j].text for j in range(k)]
            if window == anchor or [_norm_token(t) for t in window] == anchor_norm:
                return pos + k
    return None


def join_stabilized(
    committed: str,
    unstable: str,
    *,
    space_between: bool | None = None,
) -> str:
    """Join committed prefix and unstable tail with language-appropriate spacing."""
    explicit_space = bool(
        (committed and committed[-1].isspace())
        or (unstable and unstable[0].isspace())
    )
    committed = committed.strip()
    unstable = unstable.strip()
    if not committed:
        return unstable
    if not unstable:
        return committed
    if space_between is not None:
        return f"{committed} {unstable}" if space_between else committed + unstable
    if _is_cjk_char(committed[-1]) and _is_cjk_char(unstable[0]):
        return committed + unstable
    if _is_cjk_char(committed[-1]) or _is_cjk_char(unstable[0]):
        return f"{committed} {unstable}" if explicit_space else committed + unstable
    return f"{committed} {unstable}"


class LocalAgreementStabilizer:
    """LocalAgreement-2 prefix stabilizer for live streaming ASR drafts.

    A token prefix is committed once two consecutive hypotheses agree on it.
    Committed tokens grow monotonically until ``reset()`` is called.
    """

    def __init__(self) -> None:
        self._committed: list[_Token] = []
        self._unstable: list[_Token] = []
        self._prev: list[_Token] = []

    @property
    def committed_text(self) -> str:
        return _detokenize(self._committed)

    @property
    def unstable_text(self) -> str:
        return _detokenize(self._unstable)

    @property
    def boundary_space(self) -> bool:
        if not self._committed or not self._unstable:
            return False
        return _needs_space(self._committed[-1], self._unstable[0])

    @property
    def full_text(self) -> str:
        return join_stabilized(
            self.committed_text,
            self.unstable_text,
            space_between=self.boundary_space,
        )

    def reset(self) -> None:
        self._committed.clear()
        self._unstable.clear()
        self._prev.clear()

    def update(self, hypothesis: str) -> tuple[str, str]:
        """Ingest the latest full-utterance hypothesis and return ``(committed, unstable)``."""
        new_tokens = _tokenize(hypothesis.strip() if hypothesis else "")
        if not new_tokens:
            self._unstable = []
            return _detokenize(self._committed), ""

        if not self._prev:
            self._prev = new_tokens
            if not self._committed:
                self._unstable = list(new_tokens)
                return "", _detokenize(self._unstable)
            end = _align_committed_end(self._committed, new_tokens)
            tail = new_tokens[end:] if end is not None else new_tokens[len(self._committed) :]
            self._unstable = list(tail)
            return _detokenize(self._committed), _detokenize(self._unstable)

        lcp = _lcp_len(self._prev, new_tokens)
        c_len = len(self._committed)

        if lcp > 0:
            lcp_tokens = new_tokens[:lcp]
            if c_len == 0:
                self._committed = list(lcp_tokens)
            else:
                end_in_lcp = _align_committed_end(self._committed, lcp_tokens)
                if end_in_lcp is not None and end_in_lcp < lcp:
                    self._committed.extend(lcp_tokens[end_in_lcp:])

        end_in_new = _align_committed_end(self._committed, new_tokens)
        if end_in_new is not None:
            unstable_tokens = new_tokens[end_in_new:]
        else:
            unstable_tokens = new_tokens[len(self._committed) :]

        self._unstable = list(unstable_tokens)
        self._prev = new_tokens
        return _detokenize(self._committed), _detokenize(self._unstable)


def edit_flicker_rate(drafts: list[str], final_text: str) -> float:
    """Compute normalized prefix-revision churn across progressive drafts into ``final_text``.

    Returns ``0.0`` when every draft is a monotonic prefix of the next hypothesis
    and ``final_text``, and approaches ``1.0`` when every displayed token is
    rewritten at each step.
    """
    if not drafts:
        return 0.0
    sequence = [_tokenize((d or "").strip()) for d in drafts]
    sequence.append(_tokenize((final_text or "").strip()))

    total_erased = 0
    total_shown = 0
    for prev_toks, curr_toks in zip(sequence, sequence[1:], strict=False):
        if not prev_toks:
            continue
        common = _lcp_len(prev_toks, curr_toks)
        total_erased += len(prev_toks) - common
        total_shown += len(prev_toks)
    if total_shown == 0:
        return 0.0
    return total_erased / total_shown
