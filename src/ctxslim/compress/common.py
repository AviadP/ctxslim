"""Shared helpers: line splitting, control-sequence cleanup, markers.

Line numbers everywhere in ctxslim are 1-based over `text.split("\\n")` of the
stored original — the same numbering `grep -n`, `sed -n` and editors use, and
the one `slim lines` / `slim grep` report. Cleanup below never changes the
number of such lines, so a line number printed in a digest is always valid
against the store.
"""

import re

MAX_LINE_CHARS = 500

# Severity vocabulary for command output (never applied to file contents or
# diffs, where these words are ordinary code).
IMPORTANT = re.compile(
    r"(?i:\b(?:error|fatal|panic|critical|severe|exception|traceback|"
    r"fail(?:ed|ure)?|denied|refused|unauthorized|segfault|abort(?:ed)?|"
    r"timed\s+out|warn(?:ing)?)\b)"
    r"|[A-Za-z]+(?:Error|Exception)\b"
    r"|HTTP/[\d.]+\"\s*5\d\d\b"
)

_ANSI = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]"  # CSI: colours, cursor movement
    r"|\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC: titles, hyperlinks
    r"|[@-Z\\-_])"  # two-byte escapes
)


_LEX = re.compile(r"[A-Za-z]+|\d+|[^\sA-Za-z\d]+|\s+")
_CASE_SEG = re.compile(r"[A-Z]{2,}(?![a-z])|[A-Z][a-z]*|[a-z]+")
PROSE_DENSITY = 0.27  # tokens per char of ordinary prose/log text


def estimate_tokens(text: str) -> int:
    """Local BPE-class token estimate (no model files, no network): words
    split on case boundaries at ~5 chars per piece, digits ~3 per token,
    punctuation runs ~2 chars per token, indentation ~4 chars per token."""
    total = 0
    for match in _LEX.finditer(text):
        lexeme = match.group(0)
        head = lexeme[0]
        if head.isspace():
            total += (len(lexeme) + 2) // 4
        elif head.isalpha():
            for seg in _CASE_SEG.findall(lexeme):
                total += max(1, (len(seg) + 4) // 5)
        elif head.isdigit():
            total += (len(lexeme) + 2) // 3
        else:
            total += (len(lexeme) + 1) // 2
    return total


def density_scale(text: str) -> float:
    """Budget multiplier in (0.5, 1]: hex, paths and numbers cost up to twice
    the tokens per char that prose does, so their digests get fewer chars for
    the same token budget."""
    sample = text[:20_000]
    if not sample:
        return 1.0
    density = estimate_tokens(sample) / len(sample)
    return max(0.5, min(1.0, PROSE_DENSITY / density)) if density else 1.0


def split_lines(text: str) -> list[str]:
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


_ERASE = re.compile(r"\x1b\[[012]?K")  # erase (part of) the line
_NOT_WORDS = re.compile(r"[^\w\s]+")
_SPACES = re.compile(r"\s+")
_DIGITS = re.compile(r"\d+")
RECORD_SEPARATOR = " ␍ "


def strip_control(text: str) -> str:
    """Remove terminal control noise: ANSI escapes and carriage-return redraws.

    A progress bar redrawn 40 times with `\r` is one visible line; colour
    codes are invisible. Both cost tokens and break pattern matching. The
    result is what a terminal would show once the command has finished.

    A bare `\r` is only treated as a redraw when it behaves like one. Text
    whose *records* end in `\r` (old Mac line endings, HL7 segments) keeps
    every record, joined visibly on one line — never silently overwritten.
    """
    if "\r" in text:
        text = text.replace("\r\n", "\n")
        returns = text.count("\r")
        if returns:
            # hardly any line feeds for all those returns: `\r` is the line ending
            records = returns >= 20 and text.count("\n") * 100 < returns
            text = "\n".join(
                _redraw(line, records) if "\r" in line else line for line in text.split("\n")
            )
    if "\x1b" in text:
        text = _ANSI.sub("", text)
    return text


def _shape(segment: str) -> str:
    """What stays the same between two redraws of one progress line: the
    words. Numbers, bars, spinners and padding are what a redraw changes."""
    return _SPACES.sub(" ", _DIGITS.sub("#", _NOT_WORDS.sub("·", segment))).strip()


def _redraw(line: str, records: bool) -> str:
    segments = [(bool(_ERASE.search(raw)), _ANSI.sub("", raw)) for raw in line.split("\r")]
    visible = [seg for _, seg in segments if seg]
    if not records:
        # redraws of one line look alike; many different-looking segments are data
        records = len({_shape(seg) for seg in visible}) > max(2, len(visible) // 5)
    if records:
        return RECORD_SEPARATOR.join(visible)
    shown = ""
    for erased, seg in segments:
        if erased:
            shown = seg  # the line was cleared: nothing of the old text remains
        elif seg:
            shown = seg + shown[len(seg):]  # plain overwrite: a longer old tail stays
    return shown


def clip(line: str, limit: int = MAX_LINE_CHARS) -> str:
    if len(line) > limit:
        return line[:limit] + f"… [+{len(line) - limit} chars]"
    return line


def omitted(first: int, last: int, note: str = "") -> str:
    """Marker for elided lines `first..last` (1-based, inclusive)."""
    n = last - first + 1
    span = f"line {first}" if n == 1 else f"lines {first}–{last}"
    extra = f"; {note}" if note else ""
    return f"[… {span} omitted{extra} …]"

