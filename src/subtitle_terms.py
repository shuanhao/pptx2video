"""Load a user-maintained subtitle protection list; never rewrite narration."""
import logging
import re
import sys
import unicodedata
from pathlib import Path
from typing import Optional, Tuple, Union

_LOGGER = logging.getLogger(__name__)
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TERMS_PATH = _PROJECT_ROOT / "config" / "subtitle_protected_terms.txt"
if not DEFAULT_TERMS_PATH.exists() and not (_PROJECT_ROOT / "pyproject.toml").exists():
    # Wheel installs place the editable data file under the environment prefix.
    DEFAULT_TERMS_PATH = Path(sys.prefix) / "config" / "subtitle_protected_terms.txt"


def load_protected_terms(path: Optional[Union[str, Path]] = None) -> Tuple[str, ...]:
    """Read on every call so edits are not hidden by a process-wide cache."""
    source = Path(path) if path is not None else DEFAULT_TERMS_PATH
    try:
        lines = source.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError) as exc:
        raise ValueError(
            f"Cannot read subtitle protection list {source}: {exc}. "
            "Use a UTF-8 text file; keep an empty file to disable custom terms."
        ) from exc
    terms = {line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")}
    return tuple(sorted(terms, key=lambda value: (-len(value), value)))


def protected_term_spans(
    text: str, terms: Tuple[str, ...], max_width: int,
) -> Tuple[Tuple[int, int], ...]:
    """Literal, case-sensitive, longest-first matching in unchanged text.

    Latin/digit edges must not match inside a longer ASCII identifier.
    Adjacent Chinese text is allowed. No matches cross a paragraph newline.
    Oversized matched terms are explicitly reported and left to legacy splitting.
    """
    if not terms:
        return ()
    # Sort here as well: file order and caller order must never select a winner.
    options = []
    for term in sorted(set(terms), key=lambda value: (-len(value), value)):
        prefix = r"(?<![A-Za-z0-9_])" if re.match(r"[A-Za-z0-9_]", term) else ""
        suffix = r"(?![A-Za-z0-9_])" if re.search(r"[A-Za-z0-9_]$", term) else ""
        options.append(prefix + re.escape(term) + suffix)
    pattern = re.compile("(?=(" + "|".join(options) + "))")
    spans = []
    warned = set()
    for match in pattern.finditer(text):
        value = match.group(1)
        if "\n" in value or "\r" in value:
            continue
        # Match the segmenter's display-width calculation without an import cycle.
        width = sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in value)
        if width > max_width:
            if value not in warned:
                _LOGGER.warning(
                    "Subtitle protected term %r has width %s above limit %s; "
                    "protection is disabled for this term and it may be split.",
                    value, width, max_width,
                )
                warned.add(value)
            continue
        spans.append(match.span(1))
    # Resolve partial overlaps by longest phrase, then earliest occurrence.
    # Never union a chain of overlapping phrases into an unbounded new phrase.
    selected = []
    for a, b in sorted(spans, key=lambda span: (-(span[1] - span[0]), span[0])):
        if not any(a < end and start < b for start, end in selected):
            selected.append((a, b))
    return tuple(sorted(selected))
