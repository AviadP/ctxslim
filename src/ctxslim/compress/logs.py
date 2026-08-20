"""Log compression: pattern-frequency digest.

Lines are normalized into templates (digit runs and long hex runs
wildcarded). When the output is dominated by repeating patterns, the digest
keeps a small chronological skeleton — head window, error/warning lines with
their indented continuation (traceback frames), tail window — and appends a
frequency block: the top patterns by count, each shown as its first verbatim
occurrence. Counts make the digest carry strictly more signal than a blind
window at a fraction of the tokens.

When lines don't repeat (commit lists, unique records), a plain head/tail
window is used instead — a frequency table of singletons would say nothing.
"""

import re
from collections import Counter

IMPORTANT = re.compile(
    r"(?i:\b(?:error|fatal|panic|critical|severe|exception|traceback|"
    r"fail(?:ed|ure)?|denied|refused|unauthorized|segfault|abort(?:ed)?|"
    r"timed\s+out|warn(?:ing)?)\b)"
    r"|[A-Za-z]+(?:Error|Exception)\b"
    r"|HTTP/[\d.]+\"\s*5\d\d\b"
)

HEAD_LINES = 10
TAIL_LINES = 8
WINDOW_HEAD = 40  # plain-window mode (non-repetitive content)
WINDOW_TAIL = 15
IMPORTANT_PER_TEMPLATE = 4
MAX_IMPORTANT = 60
CONTEXT_AFTER_IMPORTANT = 6  # indented continuation lines (traceback frames)
TOP_PATTERNS = 24
MIN_PATTERN_COVERAGE = 0.3  # repeating lines needed to prefer frequency mode
MAX_LINE_CHARS = 500

_HEX = re.compile(r"0x[0-9a-fA-F]+|[0-9a-fA-F]{8,}")
_NUM = re.compile(r"\d+")


def looks_log_like(text: str) -> bool:
    lines = text.splitlines()
    if len(lines) < 50:
        return False
    return len(text) / len(lines) < 300


def _normalize(line: str) -> str:
    return _NUM.sub("#", _HEX.sub("#x", line))


def compress_logs(text: str) -> str:
    lines = text.splitlines()
    n = len(lines)
    templates = [_normalize(line) for line in lines]
    counts = Counter(templates)

    repeating = sum(c for c in counts.values() if c >= 2)
    frequency_mode = repeating / n >= MIN_PATTERN_COVERAGE
    head = HEAD_LINES if frequency_mode else WINDOW_HEAD
    tail = TAIL_LINES if frequency_mode else WINDOW_TAIL
    window = set(range(min(head, n))) | set(range(max(0, n - tail), n))

    keep: list[int] = []
    important_shown: Counter = Counter()
    important_total = 0
    context_left = 0
    for i, line in enumerate(lines):
        tpl = templates[i]
        important = bool(IMPORTANT.search(line))
        if i in window:
            keep.append(i)
        elif important:
            if (
                important_shown[tpl] < IMPORTANT_PER_TEMPLATE
                and important_total < MAX_IMPORTANT
            ):
                keep.append(i)
        elif context_left and line[:1] in (" ", "\t"):
            keep.append(i)
            context_left -= 1
        else:
            context_left = 0
            continue
        if important:
            important_shown[tpl] += 1
            important_total += 1
            context_left = CONTEXT_AFTER_IMPORTANT

    out: list[str] = []
    prev = -1
    for i in keep:
        if i != prev + 1:
            out.append(f"[… {i - prev - 1} lines omitted …]")
        out.append(_clip(lines[i]))
        prev = i

    if frequency_mode:
        out.append("")
        out.extend(_frequency_block(lines, templates, counts))
    return "\n".join(out)


def _frequency_block(lines: list[str], templates: list[str], counts: Counter) -> list[str]:
    first_at: dict[str, int] = {}
    for i, tpl in enumerate(templates):
        if tpl not in first_at:
            first_at[tpl] = i
    repeated = [(tpl, c) for tpl, c in counts.items() if c >= 2]
    repeated.sort(key=lambda tc: (-tc[1], first_at[tc[0]]))
    covered = sum(c for _, c in repeated)
    block = [
        f"[{len(lines)} lines, {len(repeated)} repeating patterns "
        f"({covered} lines); top patterns, first occurrence each:]"
    ]
    for tpl, count in repeated[:TOP_PATTERNS]:
        block.append(f"×{count}\t{_clip(lines[first_at[tpl]])}")
    if len(repeated) > TOP_PATTERNS:
        rest = sum(c for _, c in repeated[TOP_PATTERNS:])
        block.append(f"[… {len(repeated) - TOP_PATTERNS} more patterns ({rest} lines) …]")
    return block


def _clip(line: str) -> str:
    if len(line) > MAX_LINE_CHARS:
        return line[:MAX_LINE_CHARS] + f"… [{len(line) - MAX_LINE_CHARS} more chars]"
    return line
