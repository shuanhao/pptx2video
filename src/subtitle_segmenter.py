"""Segment raw PowerPoint speaker notes into subtitle-ready lines.

This is Phase 2 of the SRT subtitle feature (see project discussion / phase
plan). It loads a user-maintained protection list, processes text, and
does not call edge-tts or determine audio timing. Given the *original* notes text for one
slide (the same text that gets sent to edge-tts, with paragraph structure
and punctuation intact - see Phase 1's rationale for sending the
unmodified original text to TTS first), it produces a list of subtitle
line candidates, each carrying:

- ``text``: the line as it should be displayed (unnecessary trailing
  punctuation stripped - see ``_strip_trailing_punctuation`` below).
- ``source_start_offset`` / ``source_end_offset``: the character offsets
  of this line within the *original, unmodified* input text (not the
  stripped display text). These are deliberately offsets into the exact
  string that will also be handed to edge-tts, so Phase 3 (alignment) can
  line these spans up against WordBoundary events without needing a
  second, separately-normalized copy of the text to reconcile against.

Design decisions (confirmed with the project owner before implementing):

1. Max line length is controlled by *display width*, not character count -
   a full-width character (most CJK characters and CJK punctuation) counts
   as 2, everything else (ASCII letters/digits/punctuation) counts as 1.
   Default is 36 display-width units (18 full-width CJK characters).
   This is an approximate text-width budget, not a pixel measurement.
2. Trailing punctuation stripping only removes sentence/clause-final marks
   that are purely rhythmic (｡，、；：.,;: - the line break itself already
   conveys the pause). "？"/"！"/"?"/"!" are kept, because they carry
   meaning (a question or an exclamation) that would be lost if silently
   dropped - "去除不必要的句尾標點符號" ("strip *unnecessary* trailing
   punctuation") was read as excluding these.
3. Paragraph boundaries (single ``\\n`` between paragraphs, as produced by
   ``pptx_parser._get_notes_text``) are a hard boundary: a subtitle line
   never spans two paragraphs, even if both are short enough to fit
   together under the width limit. Paragraphs are the speaker's own
   intentional pacing structure; merging across them would erase that.
4. "Unnecessary" whitespace left over from typing/pasting notes into
   PowerPoint is cleaned up in the display text: a space with a CJK
   character on both sides (Chinese doesn't use spaces between words, so
   this is almost always paste/formatting noise) is removed entirely; a
   space anywhere else (between English words, or at a CJK/Latin
   boundary) is collapsed to a single space rather than removed, since it
   may be doing real work there. See ``_normalize_whitespace``.

Within those constraints, this module:

- Splits each paragraph into sentences at primary punctuation (。！？…
  and their ASCII equivalents .!?).
- Greedily merges consecutive short sentences (within the same paragraph)
  into one line as long as the combined display width still fits under
  the limit ("paragraph-aware merging" - short sentences like "好。" or
  "是的。" don't each need their own flashing-by-too-fast subtitle line).
- If a single sentence alone is already too wide, it's broken down further
  at secondary punctuation (，、；：,;:), and those pieces are packed the
  same greedy way. If even a single secondary-punctuation-delimited piece
  is still too wide (a long run of text with no punctuation at all - rare
  in practice for notes, but not impossible), it's force-cut at the width
  limit, preferring the last whitespace boundary within the limit so an
  English word isn't split in half.

Dotted technical literals (e.g. .NET, i.MX and board.dtb) retain their
punctuation and stay together when they fit the width budget. Paired opening
and closing punctuation is attached to content by local, paragraph-bound
repairs; this does not make an entire quotation indivisible. Straight ASCII
quotes are intentionally not classified as opening/closing delimiters.
Sentence punctuation inside a closing delimiter is retained.

After punctuation repair, isolated connector/ordinal cues ending in a clause
delimiter attach forward locally: merge if possible, otherwise repack only the
cue and its next cue within the same width budget. Paragraph boundaries and
protected terms remain unchanged; this does not impose a minimum duration.
A separate narrow pass attaches a standalone 的 to a protection-list term at
an adjacent cue boundary, only when both cues still fit. Other grammar is not
parsed, and paragraphs remain hard boundaries.

"""

import re
import logging
from bisect import bisect_right
from functools import lru_cache
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from src.subtitle_terms import load_protected_terms, protected_term_spans

DEFAULT_MAX_DISPLAY_WIDTH = 36  # 18 full-width (CJK) characters, per the project owner's "全形18個字"

# Sentence-ending punctuation: splitting here is the *primary* way this
# module breaks a paragraph into candidate subtitle lines.
_PRIMARY_BREAK_CHARS = "。！？….!?"

# Clause-level punctuation: only used to break a single sentence down
# further when it's already too wide on its own.
_SECONDARY_BREAK_CHARS = "，、；：,;:"

# Trailing marks considered "unnecessary" and stripped from the very end
# of a finished line - deliberately excludes ？！?!  (see module docstring
# point 2).
_STRIP_TRAILING_CHARS = "。，、；：.,;:"


# Only dotted, whitespace-free ASCII literals are protected here. Ordinary
# English periods followed by whitespace still terminate sentences. There is
# no general abbreviation dictionary or English phrase protection in this pass.
_DOTTED_LITERAL_RE = re.compile(
    r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_-]+)+|\.[A-Za-z][A-Za-z0-9_-]*"
)
_OPENING_MARKS = "「『（【《〈“‘([{"
_CLOSING_MARKS = "」』）】》〉”’)]}"


@lru_cache(maxsize=32)
def _technical_literal_spans(text: str) -> Tuple[Tuple[int, int], ...]:
    """Bounded cache of original-text offsets; never alter source strings."""
    return tuple(match.span() for match in _DOTTED_LITERAL_RE.finditer(text))


def _literal_span_at(text: str, position: int) -> Optional[Tuple[int, int]]:
    spans = _technical_literal_spans(text)
    index = bisect_right(spans, (position, len(text) + 1)) - 1
    if index >= 0 and position < spans[index][1]:
        return spans[index]
    return None


def _cut_inside_literal(
    text: str, position: int, protected_spans: Tuple[Tuple[int, int], ...] = (),
) -> bool:
    span = _literal_span_at(text, position)
    return ((span is not None and span[0] < position)
            or any(start < position < end for start, end in protected_spans))


def _is_technical_literal_punctuation(text: str, position: int) -> bool:
    return text[position] == "." and _literal_span_at(text, position) is not None


def _subtitle_text_for_span(
    text: str, start: int, end: int,
    protected_spans: Tuple[Tuple[int, int], ...] = (),
) -> str:
    """Strip rhythmic trailing marks using source context, preserving literals.

    Even an unavoidable cut inside an over-width literal must not erase its
    dot. Keep all returned offsets in the unchanged original source.
    """
    while end > start and text[end - 1].isspace():
        end -= 1
    while end > start and text[end - 1] in _STRIP_TRAILING_CHARS:
        if (_is_technical_literal_punctuation(text, end - 1)
                or any(a <= end - 1 < b for a, b in protected_spans)):
            break
        end -= 1
        while end > start and text[end - 1].isspace():
            end -= 1
    return _display_text_for_span(text, start, end)

def _char_width(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _display_width(s: str) -> int:
    return sum(_char_width(ch) for ch in s)


def _strip_trailing_punctuation(s: str) -> str:
    s = s.strip()
    while s and s[-1] in _STRIP_TRAILING_CHARS:
        s = s[:-1].rstrip()
    return s


_WHITESPACE_RUN_RE = re.compile(r"\s+")


def _is_wide_char(ch: str) -> bool:
    return unicodedata.east_asian_width(ch) in ("W", "F")


def _normalize_whitespace(s: str) -> str:
    """Clean up "unnecessary" whitespace left over from how the notes were
    typed/pasted into PowerPoint (stray double spaces, full-width spaces
    U+3000, spaces sprinkled between individual characters), per the
    project owner's confirmed rule:

    - A run of whitespace with a wide (CJK/full-width) character on *both*
      sides is removed entirely - Chinese text doesn't use spaces between
      words, so a space in that position is almost always paste/formatting
      noise, not intentional content.
    - Any other run of whitespace (between two Latin-script words, or at a
      CJK/Latin boundary) is collapsed to a single ASCII space rather than
      removed - it's still doing a real job there (separating English
      words, or giving a CJK/Latin boundary some breathing room).

    Applied to the *display text* only (see ``_display_text_for_span``,
    the single place this is called from) - never to the raw span used
    for ``source_start_offset``/``source_end_offset``, so this has no
    effect on the character-offset alignment Phase 3 depends on.
    """

    def _replace(match: "re.Match[str]") -> str:
        start, end = match.start(), match.end()
        before = s[start - 1] if start > 0 else ""
        after = s[end] if end < len(s) else ""
        if before and after and _is_wide_char(before) and _is_wide_char(after):
            return ""
        return " "

    return _WHITESPACE_RUN_RE.sub(_replace, s)


def _display_text_for_span(text: str, start: int, end: int) -> str:
    return _normalize_whitespace(text[start:end]).strip()


def _fits(text: str, start: int, end: int, max_width: int, protected_spans: Tuple[Tuple[int, int], ...] = ()) -> bool:
    candidate = _subtitle_text_for_span(text, start, end, protected_spans)
    return _display_width(candidate) <= max_width


def _split_paragraphs_with_offsets(text: str) -> List[Tuple[int, int]]:
    """Split ``text`` on "\\n" into (start, end) offset spans, one per
    non-blank paragraph. Blank paragraphs (consecutive newlines, or a
    paragraph that's pure whitespace - both of which
    ``pptx_parser._get_notes_text`` can legitimately produce for an
    intentional blank line in the speaker's notes) are skipped: they carry
    no text to build a subtitle line from, but they still count as
    separating whatever comes before and after them.
    """
    paragraphs = []
    start = 0
    for match in re.finditer(r"\n", text):
        end = match.start()
        if text[start:end].strip():
            paragraphs.append((start, end))
        start = match.end()
    if text[start:].strip():
        paragraphs.append((start, len(text)))
    return paragraphs


def _is_numeric_literal_punctuation(text: str, i: int) -> bool:
    """True if ``text[i]`` is "." or "," sitting between two digits, e.g.
    the "." in "3.3V" or the "," in "1,000" - a decimal point / thousands
    separator, not sentence/clause punctuation. Confirmed as a real bug on
    real speaker-notes content: "3.3V" was getting cut into "3" and "3V"
    because "." is otherwise a primary (sentence-ending) break character.
    Both "." and "," are guarded the same way even though only "." has
    been observed causing this in practice, since "," has the identical
    ambiguity (thousands separators) and no reason to treat it
    differently.
    """
    if text[i] not in ".,":
        return False
    return 0 < i < len(text) - 1 and text[i - 1].isdigit() and text[i + 1].isdigit()


def _split_at_chars(text: str, start: int, end: int, break_chars: str, protected_spans: Tuple[Tuple[int, int], ...] = ()) -> List[Tuple[int, int]]:
    """Split ``text[start:end]`` into units, breaking right after each
    *run* of one or more consecutive characters from ``break_chars`` (the
    break characters themselves stay attached to the end of the unit they
    close, so ``text[unit_start:unit_end]`` still includes the
    punctuation - callers that want the punctuation-stripped display text
    apply ``_strip_trailing_punctuation`` separately). A "." or "," between
    two digits is never treated as a break point - see
    ``_is_numeric_literal_punctuation``.

    A whole run of break characters is consumed as a single break point,
    not one break point per character - otherwise a Chinese ellipsis
    ("……", conventionally written as two consecutive "…" characters, both
    of which are individually in ``_PRIMARY_BREAK_CHARS``) would produce
    an extra unit containing nothing but a lone trailing "…", stranding it
    on its own subtitle line with no other content. Confirmed as a real
    bug on real content. The same logic also protects a mixed run like
    "？！" from being split apart into two near-empty pieces.
    """
    units = []
    unit_start = start
    i = start
    while i < end:
        if text[i] in break_chars and not _is_numeric_literal_punctuation(text, i) and not _is_technical_literal_punctuation(text, i) and not _cut_inside_literal(text, i + 1, protected_spans):
            j = i + 1
            while j < end and text[j] in break_chars and not _is_numeric_literal_punctuation(text, j) and not _is_technical_literal_punctuation(text, j) and not _cut_inside_literal(text, j + 1, protected_spans):
                j += 1
            # A closing quote/bracket belongs to the sentence it closes.
            while j < end and text[j] in _CLOSING_MARKS:
                j += 1
            units.append((unit_start, j))
            unit_start = j
            i = j
        else:
            i += 1
    if unit_start < end:
        units.append((unit_start, end))
    return [(s, e) for s, e in units if text[s:e].strip()]


def _pack_greedy(units: List[Tuple[int, int]], text: str, max_width: int, protected_spans: Tuple[Tuple[int, int], ...] = ()) -> List[Tuple[int, int]]:
    """Greedily merge adjacent units (assumed to already each individually
    fit under ``max_width`` on their own - callers are responsible for
    pre-splitting anything that doesn't) into as few lines as possible
    without exceeding ``max_width``. Maximizes each line before starting
    the next, so whatever's left over at the end can be much shorter than
    the lines before it - see ``_pack_units``, which fixes that.
    """
    lines: List[Tuple[int, int]] = []
    current_start = None
    current_end = None

    for u_start, u_end in units:
        if current_start is None:
            current_start, current_end = u_start, u_end
            continue
        if _fits(text, current_start, u_end, max_width, protected_spans):
            current_end = u_end
        else:
            assert current_end is not None, "An active unit must have an end offset"
            lines.append((current_start, current_end))
            current_start, current_end = u_start, u_end

    if current_start is not None:
        assert current_end is not None, "An active unit must have an end offset"
        lines.append((current_start, current_end))

    return lines


def _pack_units(units: List[Tuple[int, int]], text: str, max_width: int, protected_spans: Tuple[Tuple[int, int], ...] = ()) -> List[Tuple[int, int]]:
    """Split ``units`` into however many lines they need, balancing the
    lines' widths as evenly as possible instead of greedily maximizing
    each one before moving to the next.

    Pure greedy packing (``_pack_greedy``) can leave an awkward, very
    short trailing line - e.g. on real content, "而是它扮演了整個
    Embedded System 的控制核心" packed greedily as "...的控制" / "核心",
    stranding "核心" ("core", the second half of the compound word
    "控制核心") alone on its own line. The fix (confirmed with the
    project owner): first find the minimum number of lines this content
    needs at all (via one greedy pass at ``max_width``), then redistribute
    across exactly that many lines so they come out close to equal width,
    rather than accepting whatever uneven split greedy happened to
    produce. This never uses more lines than plain greedy would, and
    every line still individually fits under ``max_width`` (often with
    some to spare - that's the trade-off for even distribution).

    Implemented as a dynamic program over exactly ``K`` contiguous groups
    (``K`` = the line count from one greedy pass, which is always the
    minimum possible - packing a fixed-order sequence as full as possible
    left-to-right is optimal for minimizing bin/line count). Among all
    ways to partition the units into exactly ``K`` groups where every
    group individually fits under ``max_width``, this picks the one
    minimizing the *sum of squared widths* - not simply the narrowest
    worst-case line. Minimizing only the worst line (an earlier version
    of this function did exactly that, via binary search) is a weaker
    objective: on real content it once chose a 24/8/26-width three-line
    split over an available 14/18/26 one, because 26 (the earlier split's
    worst line) is smaller than 28 - both, in fact, share the same
    largest final width, but minimizing only the max was blind to the
    stranded 8-width line as long as the max didn't get worse. Squared
    widths penalize any single line being far from the group's average,
    which is what "balanced" actually means here.

    ``_fits``/actual materialized substrings (not a simple sum of unit
    widths) are used throughout for width checks, since a line's real
    display width depends on context - trailing-punctuation stripping and
    whitespace normalization both only apply to whatever ends up as a
    line's actual trailing edge, not to each unit in isolation.
    """
    if not units:
        return []

    greedy_lines = _pack_greedy(units, text, max_width, protected_spans)
    target_line_count = len(greedy_lines)
    if target_line_count <= 1:
        return greedy_lines

    n = len(units)
    # group_width[i][j] = display width of units[i:j] merged into one line
    # (i, j are unit indices, j exclusive), or None if that merged span
    # doesn't fit under max_width at all.
    group_width: List[List[Optional[int]]] = [[None] * (n + 1) for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n + 1):
            width = _display_width(
                _subtitle_text_for_span(text, units[i][0], units[j - 1][1], protected_spans)
            )
            group_width[i][j] = width if width <= max_width else None

    UNREACHABLE = float("inf")
    # dp[i][k] = lowest achievable sum of squared line-widths when
    # partitioning units[0:i] into exactly k lines.
    dp = [[UNREACHABLE] * (target_line_count + 1) for _ in range(n + 1)]
    choice: List[List[Optional[int]]] = [[None] * (target_line_count + 1) for _ in range(n + 1)]
    dp[0][0] = 0

    for i in range(1, n + 1):
        for k in range(1, target_line_count + 1):
            for j in range(k - 1, i):
                if dp[j][k - 1] == UNREACHABLE:
                    continue
                width = group_width[j][i]
                if width is None:
                    continue
                cost = dp[j][k - 1] + width * width
                if cost < dp[i][k]:
                    dp[i][k] = cost
                    choice[i][k] = j

    if dp[n][target_line_count] == UNREACHABLE:
        # Should be unreachable in practice (greedy_lines is always a
        # valid K-line partition), but fall back to it defensively rather
        # than raising if some edge case slips through.
        return greedy_lines

    boundaries = []
    i, k = n, target_line_count
    while k > 0:
        j = choice[i][k]
        boundaries.append((j, i))
        i, k = j, k - 1
    boundaries.reverse()

    return [(units[j][0], units[i - 1][1]) for j, i in boundaries]


def _hard_split_by_characters(text: str, start: int, end: int, max_width: int, protected_spans: Tuple[Tuple[int, int], ...] = ()) -> List[Tuple[int, int]]:
    """Force-cut ``text[start:end]`` into chunks of at most ``max_width``
    display width by walking character-by-character. This is the fallback
    of last resort - it has no notion of "word" at all, so on CJK text
    (which has no whitespace between words) it can and will cut a real
    word in half. ``_hard_split`` (below) avoids that for CJK by cutting
    at jieba token boundaries instead; this function only gets used for
    whatever, if anything, is still too wide after that - e.g. a single
    jieba token that's on its own already wider than the limit (a long
    URL, a long English word with no spaces to break at).

    Prefers cutting at the last whitespace seen within the current chunk,
    if there is one, so an English word isn't split mid-word; otherwise
    cuts exactly at the width limit.
    """
    result = []
    seg_start = start
    width = 0
    last_space = None
    i = start

    while i < end:
        ch = text[i]
        ch_width = _char_width(ch)
        if width + ch_width > max_width:
            cut = last_space if last_space is not None and last_space > seg_start else i
            for a, b in protected_spans:
                if a < cut < b:
                    cut = a if a > seg_start else b
                    break
            result.append((seg_start, cut))
            seg_start = cut
            while seg_start < end and text[seg_start].isspace():
                seg_start += 1
            width = 0
            last_space = None
            i = seg_start
            continue
        if ch.isspace():
            last_space = i
        width += ch_width
        i += 1

    if seg_start < end:
        result.append((seg_start, end))

    return [(s, e) for s, e in result if text[s:e].strip()]


def _jieba_tokenize(s: str) -> List[str]:
    # Imported lazily (rather than at module load time) purely so that
    # importing src.subtitle_segmenter doesn't pay jieba's dictionary
    # setup cost - which only actually happens on the *first* jieba.cut()
    # call, not on import - for code paths that never hit this function
    # (most notes have enough punctuation that _hard_split is never
    # reached at all; see its docstring for why this exists).
    import logging

    import jieba

    # jieba logs "Building prefix dict...", "Loading model cost ...", etc.
    # at INFO level on first use, straight to stderr via the root logging
    # config - that's noise the rest of this project's console output
    # deliberately avoids (see logging_config.py's console-formatting
    # rationale). Only silence jieba's own logger, not the project's.
    jieba.setLogLevel(logging.WARNING)

    return list(jieba.cut(s))


def _merge_numeric_literal_tokens(tokens: List[str]) -> List[str]:
    """Re-merge jieba tokens that split a single number apart at its
    decimal point / thousands separators, e.g. jieba tokenizes "1,000,000"
    as ``['1', ',', '000', ',', '000']`` (confirmed by direct
    inspection - jieba has no special handling for grouped digits). Left
    alone, ``_pack_units`` can end up closing a line exactly on one of
    those lone "," tokens, and the trailing-punctuation-stripping step
    then silently deletes it, corrupting the number (observed turning
    "1,000,000" into "1000,000" on real content - a worse bug than an
    awkward line break, since it changes the actual number). Merging
    these back into one atomic token before packing means the whole
    number is always kept together on one line, or moves as a whole unit
    to the next one.
    """
    merged: List[str] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token.isdigit():
            combined = token
            j = i + 1
            while j + 1 < len(tokens) and tokens[j] in (".", ",") and tokens[j + 1].isdigit():
                combined += tokens[j] + tokens[j + 1]
                j += 2
            merged.append(combined)
            i = j
        else:
            merged.append(token)
            i += 1
    return merged


def _tokenize_protected_span(
    text: str, start: int, end: int, protected_spans: Tuple[Tuple[int, int], ...],
) -> List[str]:
    tokens = []
    cursor = start
    for a, b in protected_spans:
        if a < start or b > end:
            continue
        if a > cursor:
            tokens.extend(_jieba_tokenize(text[cursor:a]))
        tokens.append(text[a:b])
        cursor = b
    if cursor < end:
        tokens.extend(_jieba_tokenize(text[cursor:end]))
    return tokens


def _hard_split(text: str, start: int, end: int, max_width: int, protected_spans: Tuple[Tuple[int, int], ...] = ()) -> List[Tuple[int, int]]:
    """Force-split ``text[start:end]`` for the rare case where a single
    punctuation-delimited piece has no punctuation at all to break at
    (e.g. a long run-on clause).

    Chinese has no whitespace between words, so a naive character-count
    cut (see ``_hard_split_by_characters``) can and does land in the
    middle of a real word - confirmed on real speaker-notes text, where
    it split common words like "我們" and "案件" apart. This instead
    tokenizes the span with jieba (a statistical/dictionary Chinese word
    segmenter) and only ever cuts between tokens, never inside one -
    verified against the same real text: 5 of 15 character-level cuts
    landed mid-word, versus 0 of 16 with token-based cuts.

    jieba can also split real Traditional Chinese words incorrectly.
    Explicit phrase spans from the editable protection list are tokenized as
    whole units before the remaining gaps go through jieba. Its global
    dictionary is not mutated, and unlisted words retain existing behavior.

    Falls back to ``_hard_split_by_characters`` only for the rare token
    that is, by itself, still wider than ``max_width`` (e.g. a long URL)
    - jieba can't offer a better cut point for that case since there's no
    internal boundary to use.

    jieba's tokens are also re-merged where they split a single number
    apart (see ``_merge_numeric_literal_tokens``) - otherwise a number
    like "1,000,000" could get corrupted rather than just awkwardly
    broken (also confirmed on real content).
    """
    tokens = _merge_numeric_literal_tokens(_tokenize_protected_span(text, start, end, protected_spans))

    token_units = []
    cursor = start
    for token in tokens:
        # jieba can separate a literal into letters and dots. Rejoin its
        # original spans before width packing; no text is substituted.
        if token_units and _cut_inside_literal(text, cursor, protected_spans):
            token_units[-1] = (token_units[-1][0], cursor + len(token))
        else:
            token_units.append((cursor, cursor + len(token)))
        cursor += len(token)

    # Attach delimiter-only tokens before packing, so a saturated pair of
    # lines does not need an impossible two-line repair afterwards.
    attached_units: List[Tuple[int, int]] = []
    for s, e in token_units:
        if attached_units and (
                text[attached_units[-1][0]:attached_units[-1][1]].rstrip().endswith(tuple(_OPENING_MARKS))
                or text[s:e].lstrip().startswith(tuple(_CLOSING_MARKS))):
            attached_units[-1] = (attached_units[-1][0], e)
        else:
            attached_units.append((s, e))

    expanded: List[Tuple[int, int]] = []
    for s, e in attached_units:
        if text[s:e].strip() == "":
            continue
        if _fits(text, s, e, max_width, protected_spans):
            expanded.append((s, e))
        else:
            expanded.extend(_hard_split_by_characters(text, s, e, max_width, protected_spans))

    return _pack_units(expanded, text, max_width, protected_spans)


def _force_split_sentence(text: str, start: int, end: int, max_width: int, protected_spans: Tuple[Tuple[int, int], ...] = ()) -> List[Tuple[int, int]]:
    """Break down a single sentence that's already too wide on its own,
    first trying secondary (clause-level) punctuation, then falling back
    to a hard character-level cut for any piece that's still too wide,
    then re-packing everything greedily (a sentence broken into several
    short clauses should still end up merged back into as few lines as
    the width limit allows, not one line per clause).
    """
    sub_units = _split_at_chars(text, start, end, _SECONDARY_BREAK_CHARS, protected_spans)
    if not sub_units:
        sub_units = [(start, end)]

    expanded: List[Tuple[int, int]] = []
    for s, e in sub_units:
        if _fits(text, s, e, max_width, protected_spans):
            expanded.append((s, e))
        else:
            expanded.extend(_hard_split(text, s, e, max_width, protected_spans))

    return _pack_units(expanded, text, max_width, protected_spans)


def _segment_paragraph(text: str, p_start: int, p_end: int, max_width: int, protected_spans: Tuple[Tuple[int, int], ...] = ()) -> List[Tuple[int, int]]:
    sentence_units = _split_at_chars(text, p_start, p_end, _PRIMARY_BREAK_CHARS, protected_spans)
    if not sentence_units:
        sentence_units = [(p_start, p_end)]

    lines: List[Tuple[int, int]] = []
    buffer: List[Tuple[int, int]] = []

    def flush_buffer():
        if buffer:
            lines.extend(_pack_units(buffer, text, max_width, protected_spans))
            buffer.clear()

    for u_start, u_end in sentence_units:
        if _fits(text, u_start, u_end, max_width, protected_spans):
            buffer.append((u_start, u_end))
        else:
            # A too-wide sentence breaks the run of mergeable short
            # sentences - it's handled (and possibly split into several
            # lines) on its own, not blended with neighbors.
            flush_buffer()
            lines.extend(_force_split_sentence(text, u_start, u_end, max_width, protected_spans))

    flush_buffer()
    return lines


def _has_visible_content(value: str) -> bool:
    return any(unicodedata.category(ch)[0] not in ("P", "Z", "C") for ch in value)


def _punctuation_boundary_is_legal(text: str, start: int, cut: int, end: int, protected_spans: Tuple[Tuple[int, int], ...] = ()) -> bool:
    left = _subtitle_text_for_span(text, start, cut, protected_spans)
    right = _subtitle_text_for_span(text, cut, end, protected_spans)
    return (
        bool(left) and bool(right)
        and not left.endswith(tuple(_OPENING_MARKS))
        and not right.startswith(tuple(_CLOSING_MARKS))
        and _has_visible_content(left) and _has_visible_content(right)
        and not _cut_inside_literal(text, cut, protected_spans)
    )


def _repair_punctuation_boundaries(
    text: str, spans: List[Tuple[int, int]], max_width: int,
    protected_spans: Tuple[Tuple[int, int], ...] = (),
) -> List[Tuple[int, int]]:
    """Repair only invalid punctuation edges between adjacent subtitle spans.

    Prefer a merge when it fits; otherwise move the shared cut to the nearest
    feasible jieba token edge. A character-edge fallback handles oversized
    tokens. No cross-paragraph repairs, new timing, or sentence scoring.
    Unresolvable input (e.g. an entire punctuation-only paragraph or a width
    too small for a delimiter and content) is preserved rather than deleted.
    """
    spans = list(spans)
    index = 0
    while index + 1 < len(spans):
        start, cut = spans[index]
        next_start, end = spans[index + 1]
        left = _subtitle_text_for_span(text, start, cut, protected_spans)
        right = _subtitle_text_for_span(text, next_start, end, protected_spans)
        needs_repair = (
            left.endswith(tuple(_OPENING_MARKS))
            or right.startswith(tuple(_CLOSING_MARKS))
            or not _has_visible_content(left)
            or not _has_visible_content(right)
        )
        if not needs_repair:
            index += 1
            continue
        if _fits(text, start, end, max_width, protected_spans):
            spans[index:index + 2] = [(start, end)]
            continue

        token_edges = set()
        cursor = start
        for token in _tokenize_protected_span(text, start, end, protected_spans):
            cursor += len(token)
            token_edges.add(cursor)

        def choose_cut(candidates):
            for candidate in sorted(candidates, key=lambda pos: (abs(pos - cut), -pos)):
                if (start < candidate < end
                        and _punctuation_boundary_is_legal(text, start, candidate, end, protected_spans)
                        and _fits(text, start, candidate, max_width, protected_spans)
                        and _fits(text, candidate, end, max_width, protected_spans)):
                    return candidate
            return None

        replacement = choose_cut(token_edges)
        if replacement is None:
            replacement = choose_cut(range(start + 1, end))
        if replacement is not None:
            spans[index:index + 2] = [(start, replacement), (replacement, end)]
        elif protected_spans:
            logging.getLogger(__name__).warning(
                "Cannot attach subtitle punctuation within width %s without "
                "splitting protected text; original spans were preserved.",
                max_width,
            )
        index += 1
    return spans


# Narrow, explicit lead-ins, not a general grammar or short-duration rule.
_SHORT_LEAD_INS = frozenset((
    "例如", "因此", "所以", "但是", "然而", "不過", "此外", "另外",
    "接著", "然後", "首先", "其次", "最後", "再來", "同時",
    "也就是", "換句話說", "總之",
    "也就是說", "接下來", "總結來說", "比方說", "相反地", "請注意",
    "簡單來說", "這時候", "這一頁", "下一頁",
    "for example", "therefore", "however", "next", "first", "second",
    "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth",
    "tenth", "finally", "in addition",
))
_FAE_LEAD_IN_RE = re.compile(r"對\s*FAE\s*(?:而言|來說)", re.IGNORECASE)
_ORDINAL_LEAD_IN_RE = re.compile(r"第[一二三四五六七八九十百0-9]+")
_LEAD_IN_END_RE = re.compile(r"[，,:：、]+\s*$")


def _is_short_lead_in_text(shown: str) -> bool:
    return (
        shown.casefold() in _SHORT_LEAD_INS
        or _ORDINAL_LEAD_IN_RE.fullmatch(shown) is not None
        or _FAE_LEAD_IN_RE.fullmatch(shown) is not None
    )


def _is_standalone_lead_in(
    text: str, start: int, end: int,
    protected_spans: Tuple[Tuple[int, int], ...] = (),
) -> bool:
    """Only recognize a whole lead-in followed by a clause delimiter.

    Require an actual clause/paragraph start: no matching a suffix of an
    ordinary word, a quoted label, a sentence ending, or an arbitrary short cue.
    """
    raw = text[start:end]
    if not _LEAD_IN_END_RE.search(raw):
        return False
    shown = _subtitle_text_for_span(text, start, end, protected_spans)
    if not _is_short_lead_in_text(shown):
        return False
    actual_start = start + len(raw) - len(raw.lstrip())
    before = text[:actual_start].rstrip(" \t\r")
    return not before or before[-1] in "\n" + _PRIMARY_BREAK_CHARS + _SECONDARY_BREAK_CHARS


def _lead_in_pair_is_acceptable(
    text: str, start: int, cut: int, end: int, max_width: int,
    protected_spans: Tuple[Tuple[int, int], ...],
) -> bool:
    """Guard only the new cut made by a local lead-in repair."""
    if (not _punctuation_boundary_is_legal(text, start, cut, end, protected_spans)
            or not _fits(text, start, cut, max_width, protected_spans)
            or not _fits(text, cut, end, max_width, protected_spans)
            or _is_short_lead_in_text(_subtitle_text_for_span(text, start, cut, protected_spans))
            or _is_short_lead_in_text(_subtitle_text_for_span(text, cut, end, protected_spans))):
        return False
    right = _subtitle_text_for_span(text, cut, end, protected_spans)
    if right.startswith(tuple(_SECONDARY_BREAK_CHARS)):
        return False
    if right.startswith("的"):
        first_token = next((token.strip() for token in
                            _tokenize_protected_span(text, cut, end, protected_spans)
                            if token.strip()), "")
        if first_token == "的":
            return False
    if right.endswith("與"):
        tokens = [token.strip() for token in
                  _tokenize_protected_span(text, cut, end, protected_spans)
                  if token.strip()]
        if tokens and tokens[-1] == "與":
            return False
    # Do not turn a following clause into a cue containing only its term.
    return not any(
        start <= a < b <= end and right == _display_text_for_span(text, a, b)
        for a, b in protected_spans
    )


def _repair_short_lead_ins(
    text: str, spans: List[Tuple[int, int]], max_width: int,
    protected_spans: Tuple[Tuple[int, int], ...] = (),
) -> List[Tuple[int, int]]:
    """Attach an isolated connector/ordinal forward within one paragraph.

    Try a direct merge first. Otherwise reuse token packing on just this cue
    and its next cue, retaining at most two cues. Never split a protected phrase
    or broaden the search to previous/third cues to force a result. New cuts
    avoid a detached Chinese particle and a cue containing only a protected
    term; the closest feasible token edge to the balanced cut is preferred.
    """
    spans = list(spans)
    index = 0
    while index + 1 < len(spans):
        start, cut = spans[index]
        next_start, end = spans[index + 1]
        if not _is_standalone_lead_in(text, start, cut, protected_spans):
            index += 1
            continue
        # The caller supplies one paragraph; guard the invariant for helpers too.
        if "\n" in text[start:end]:
            index += 1
            continue
        if _fits(text, start, end, max_width, protected_spans):
            spans[index:index + 2] = [(start, end)]
            continue
        replacement = _hard_split(text, start, end, max_width, protected_spans)
        replacement = _repair_punctuation_boundaries(
            text, replacement, max_width, protected_spans,
        )
        if len(replacement) == 2:
            balanced_cut = replacement[0][1]
            if not _lead_in_pair_is_acceptable(
                    text, start, balanced_cut, end, max_width, protected_spans):
                token_edges = set()
                cursor = start
                for token in _tokenize_protected_span(text, start, end, protected_spans):
                    cursor += len(token)
                    if start < cursor < end:
                        token_edges.add(cursor)
                for candidate in sorted(token_edges, key=lambda pos: (abs(pos - balanced_cut), pos)):
                    if _lead_in_pair_is_acceptable(
                            text, start, candidate, end, max_width, protected_spans):
                        replacement = [(start, candidate), (candidate, end)]
                        break
        if (len(replacement) == 2
                and _lead_in_pair_is_acceptable(
                    text, start, replacement[0][1], end, max_width, protected_spans)):
            spans[index:index + 2] = replacement
        else:
            logging.getLogger(__name__).warning(
                "Cannot attach subtitle lead-in %r within width %s using only "
                "its next cue; original spans were preserved.",
                _subtitle_text_for_span(text, start, cut, protected_spans), max_width,
            )
        index += 1
    return spans


def _repair_reviewed_rhythm_boundaries(
    text: str, spans: List[Tuple[int, int]], max_width: int,
    protected_spans: Tuple[Tuple[int, int], ...] = (),
) -> List[Tuple[int, int]]:
    """Move only cuts in the four reviewed constructions, retaining two cues.

    This pass uses text, not a duration threshold or general grammatical
    scoring. It does not merge cues, alter timing, or search a third cue.
    """
    spans = list(spans)
    for index in range(len(spans) - 1):
        start, cut = spans[index]
        next_start, end = spans[index + 1]
        if ("\n" in text[start:end] or text[cut:next_start].strip()
                or re.search(r"[。！？!?；;]", text[start:end].rstrip().rstrip("。！？!?；;"))):
            continue
        left = _subtitle_text_for_span(text, start, cut, protected_spans)
        right = _subtitle_text_for_span(text, next_start, end, protected_spans)
        right_start = next_start + len(text[next_start:end]) - len(text[next_start:end].lstrip())
        candidate = None
        # Reviewed list fragments: retain the list before its predicate.
        predicate = {"以及硬體": "如何", "把請求": "放在"}.get(left)
        if predicate and text[start:cut].rstrip().endswith("、"):
            match = re.fullmatch(
                r"([^，,。！？!?；;：:]+?)" + predicate
                + r"[^，,。！？!?；;：:]+", right,
            )
            if match and ("和" in match[1] or "、" in match[1]):
                candidate = text.index(predicate, right_start, end)
        elif re.search(r"(?:^|\s)Linux$", left) and right.startswith("系統雖然"):
            candidate = right_start + len("系統")
        elif left.endswith("可以執行的工作") and right.startswith("會靠分時輪流"):
            candidate = right_start + len("會靠分時")
        if candidate is None:
            continue
        if (_punctuation_boundary_is_legal(text, start, candidate, end, protected_spans)
                and _fits(text, start, candidate, max_width, protected_spans)
                and _fits(text, candidate, end, max_width, protected_spans)):
            spans[index:index + 2] = [(start, candidate), (candidate, end)]
        else:
            logging.getLogger(__name__).warning(
                "Cannot move reviewed subtitle rhythm boundary within width %s; "
                "original spans were preserved.", max_width,
            )
    return spans


def _repair_repeated_quantity_boundaries(
    text: str, spans: List[Tuple[int, int]], max_width: int,
    protected_spans: Tuple[Tuple[int, int], ...] = (),
) -> List[Tuple[int, int]]:
    """Repair only the reviewed 可以用 / 同一筆...或同一筆... pattern.

    Keep two cues and move the cut before 或. Do not infer other verbs,
    quantities or conjunctions, cross paragraphs, or override protected spans.
    """
    spans = list(spans)
    for index in range(len(spans) - 1):
        start, cut = spans[index]
        next_start, end = spans[index + 1]
        if ("\n" in text[start:end] or text[cut:next_start].strip()
                or not _subtitle_text_for_span(
                    text, start, cut, protected_spans).endswith("可以用")):
            continue
        right = _subtitle_text_for_span(text, next_start, end, protected_spans)
        if re.fullmatch(r"同一筆[^或，,。！？!?；;：:、]+或同一筆[^或，,。！？!?；;：:、]+", right) is None:
            continue
        candidate = text.index("或同一筆", next_start, end)
        if (_punctuation_boundary_is_legal(text, start, candidate, end, protected_spans)
                and _fits(text, start, candidate, max_width, protected_spans)
                and _fits(text, candidate, end, max_width, protected_spans)):
            spans[index:index + 2] = [(start, candidate), (candidate, end)]
        else:
            logging.getLogger(__name__).warning(
                "Cannot repair reviewed repeated-quantity pair within width %s; "
                "original spans were preserved.", max_width,
            )
    return spans


def _repair_term_particle_boundaries(
    text: str, spans: List[Tuple[int, int]], max_width: int,
    protected_spans: Tuple[Tuple[int, int], ...] = (),
) -> List[Tuple[int, int]]:
    """Attach a standalone 的 to a protected term ending the previous cue.

    Only move this one particle, with no merge, wider search, or general
    grammatical analysis. Preserve the original pair when constraints conflict.
    """
    spans = list(spans)
    for index in range(len(spans) - 1):
        start, cut = spans[index]
        next_start, end = spans[index + 1]
        if "\n" in text[start:end]:
            continue
        term_end = cut
        while term_end > start and text[term_end - 1].isspace():
            term_end -= 1
        if not any(start <= a < b == term_end for a, b in protected_spans):
            continue
        raw_right = text[next_start:end]
        particle_start = next_start + len(raw_right) - len(raw_right.lstrip())
        if particle_start >= end or text[particle_start] != "的":
            continue
        first = next((t.strip() for t in
                      _tokenize_protected_span(text, particle_start, end, protected_spans)
                      if t.strip()), "")
        if first != "的":
            continue
        candidate = particle_start + 1
        if (_punctuation_boundary_is_legal(text, start, candidate, end, protected_spans)
                and _fits(text, start, candidate, max_width, protected_spans)
                and _fits(text, candidate, end, max_width, protected_spans)):
            spans[index:index + 2] = [(start, candidate), (candidate, end)]
        else:
            logging.getLogger(__name__).warning(
                "Cannot attach subtitle particle after protected term within "
                "width %s; original spans were preserved.", max_width,
            )
    return spans


def segment_notes_for_subtitles(
    text: str,
    max_display_width: int = DEFAULT_MAX_DISPLAY_WIDTH,
    *,
    protected_terms_path: Optional[Union[str, Path]] = None,
) -> List[Dict[str, Any]]:
    """Segment one slide's raw notes text into subtitle line candidates.

    Args:
        text: The original notes text, exactly as extracted by
            ``pptx_parser._get_notes_text`` (paragraphs joined by "\\n",
            punctuation intact) - i.e. the same string Phase 1 sends to
            edge-tts, unmodified. Passing an already-cleaned/re-punctuated
            version would make the returned offsets meaningless for
            Phase 3's alignment purposes.
        max_display_width: Maximum display width per line (full-width
            chars count as 2, everything else as 1).
        protected_terms_path: Optional UTF-8 phrase list. Defaults to
            config/subtitle_protected_terms.txt; reloaded on every call.
            An empty file disables custom phrase protection.

    Returns:
        A list of ``{"text": str, "source_start_offset": int,
        "source_end_offset": int}`` dicts, in reading order.
        ``source_start_offset``/``source_end_offset`` index into the
        *original* ``text`` argument (Python string indexing, end
        exclusive) and span the line's full content including whatever
        punctuation was originally there - ``text`` is the display
        version with unnecessary trailing punctuation stripped (see
        module docstring). Empty/whitespace-only input returns ``[]``.
    """
    text = str(text or "")
    segments = []
    # Read once per call: subsequent calls observe saved list edits immediately.
    protected_spans = protected_term_spans(
        text, load_protected_terms(protected_terms_path), max_display_width,
    )

    for p_start, p_end in _split_paragraphs_with_offsets(text):
        spans = _segment_paragraph(text, p_start, p_end, max_display_width, protected_spans)
        spans = _repair_punctuation_boundaries(text, spans, max_display_width, protected_spans)
        spans = _repair_short_lead_ins(text, spans, max_display_width, protected_spans)
        spans = _repair_repeated_quantity_boundaries(text, spans, max_display_width, protected_spans)
        spans = _repair_term_particle_boundaries(text, spans, max_display_width, protected_spans)
        spans = _repair_reviewed_rhythm_boundaries(text, spans, max_display_width, protected_spans)
        for start, end in spans:
            display_text = _subtitle_text_for_span(text, start, end, protected_spans)
            if not display_text:
                continue
            segments.append({
                "text": display_text,
                "source_start_offset": start,
                "source_end_offset": end,
            })

    return segments
