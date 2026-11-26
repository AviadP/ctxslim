"""Logs and other repetitive command output: pattern-frequency digest.

Lines are normalized into templates (digit runs and long hex runs
wildcarded). The digest keeps a chronological skeleton — head window, every
error/warning with its indented continuation (traceback frames), tail window —
and appends the top repeating patterns with counts. Counts make it carry more
signal than a blind window at a fraction of the tokens.

This strategy is only used for output that actually is a log (timestamps or
level tokens) or actually repeats; file contents, diffs and search results
have their own strategies, and non-repetitive output gets a plain window.
"""

import re
from collections import Counter

from .common import IMPORTANT, clip
from .text import _template, render_kept, select_important

HEAD_LINES = 10
TAIL_LINES = 15  # summaries live at the end
MIN_PATTERN_COVERAGE = 0.5
MIN_PATTERN_LINE = 8  # shorter lines (blank, "}", "+") are not patterns
PATTERN_MIN_COUNT = 3
HEAVY_PATTERN = 10

_TS = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}"       # 2026-08-19 09:14 / ISO
    r"|\b\d{2}:\d{2}:\d{2}\b"                 # 09:14:02
    r"|\b[A-Z][a-z]{2} +\d{1,2} \d{2}:\d{2}"  # syslog: Aug 19 09:14
    r"|\[\d{2}/[A-Z][a-z]{2}/\d{4}"           # access log: [19/Aug/2026
)
_LEVEL = re.compile(
    r"\b(?:TRACE|DEBUG|INFO|NOTICE|WARN(?:ING)?|ERROR|FATAL|CRITICAL)\b|\blevel=\w+"
)


def log_evidence(lines: list[str]) -> float:
    """Share of lines carrying a timestamp or a level token."""
    content = [ln for ln in lines if ln.strip()]
    if not content:
        return 0.0
    sample = content[:: max(1, len(content) // 200)]
    return sum(1 for ln in sample if _TS.search(ln[:80]) or _LEVEL.search(ln[:120])) / len(sample)


def _patterns(lines: list[str]):
    templates = [_template(ln) for ln in lines]
    counts = Counter(t for t, ln in zip(templates, lines) if len(ln.strip()) >= MIN_PATTERN_LINE)
    return templates, counts


def repetition(lines: list[str]) -> float:
    """Share of substantive lines that belong to a repeating pattern."""
    _, counts = _patterns(lines)
    total = sum(counts.values())
    if total < 30:
        return 0.0
    return sum(c for c in counts.values() if c >= PATTERN_MIN_COUNT) / total


def collapse_exact(lines: list[str]) -> str:
    """Lossless: runs of byte-identical lines become one line + a count."""
    out = []
    i = 0
    while i < len(lines):
        j = i + 1
        while j < len(lines) and lines[j] == lines[i]:
            j += 1
        out.append(lines[i])
        if j - i > 1:
            out.append(f"[×{j - i} identical lines: {i + 1}–{j}]")
        i = j
    return "\n".join(out)


def compress_logs(lines: list[str], budget: int) -> str:
    n = len(lines)
    templates, counts = _patterns(lines)
    first_at: dict[str, int] = {}
    for i, tpl in enumerate(templates):
        first_at.setdefault(tpl, i)
    repeated = sorted(
        ((tpl, c) for tpl, c in counts.items() if c >= 2),
        key=lambda tc: (-tc[1], first_at[tc[0]]),
    )
    covered = sum(c for _, c in repeated)
    # One-off lines in a repetitive log are the informative ones (a stage
    # starting, a summary, a config echo): keep them like error lines.
    singletons = [i for i, tpl in enumerate(templates) if counts.get(tpl, 0) == 1]
    body = ""
    for head, tail, cap, rare_cap, top, limit in (
        (10, 15, 60, 40, 24, 240), (8, 12, 36, 26, 18, 200), (6, 9, 20, 14, 12, 160),
        (4, 6, 10, 8, 8, 140), (3, 4, 5, 4, 5, 120), (2, 2, 2, 2, 3, 100),
    ):
        window = _distinct_window(templates, counts, n, head, tail)
        extra, _ = select_important(lines, window, cap)
        singles = [i for i in singletons if i not in window]
        if len(singles) > rare_cap:
            lead = rare_cap * 3 // 4
            singles = singles[:lead] + singles[len(singles) - (rare_cap - lead):]
        keep = sorted(window | set(extra) | set(singles))
        hidden = {i for i in _all_important(lines) if i not in set(keep)}
        out = render_kept(lines, keep, limit, hidden)
        out.append("")
        out.append(f"[{n} lines; {len(repeated)} repeating pattern{'s' * (len(repeated) != 1)} "
                   f"cover {covered}; top by count, first occurrence shown:]")
        out.extend(f"×{c}\t{clip(lines[first_at[tpl]], limit)}" for tpl, c in repeated[:top])
        if len(repeated) > top:
            rest = sum(c for _, c in repeated[top:])
            out.append(f"[… {len(repeated) - top} more patterns ({rest} lines) …]")
        body = "\n".join(out)
        if len(body) <= budget:
            break
    return body


def _distinct_window(templates: list[str], counts: Counter, n: int,
                     head: int = HEAD_LINES, tail: int = TAIL_LINES) -> set[int]:
    """Head/tail window that does not spend itself on one heavy pattern: a
    line whose pattern repeats many times is shown at most a few times here —
    the pattern block carries its count."""
    window: set[int] = set()
    seen: Counter = Counter()
    for i in range(min(head, n)):
        tpl = templates[i]
        seen[tpl] += 1
        if counts.get(tpl, 0) < HEAVY_PATTERN or seen[tpl] <= 3:
            window.add(i)
    seen.clear()
    for i in range(n - 1, max(-1, n - tail - 1), -1):
        tpl = templates[i]
        seen[tpl] += 1
        if counts.get(tpl, 0) < HEAVY_PATTERN or seen[tpl] <= 2:
            window.add(i)
    return window


_important_cache: dict = {}


def _all_important(lines: list[str]) -> list[int]:
    hit = _important_cache.get("k")
    if hit is not None and hit[0] is lines:
        return hit[1]
    found = [i for i, ln in enumerate(lines) if IMPORTANT.search(ln)]
    _important_cache["k"] = (lines, found)
    return found
