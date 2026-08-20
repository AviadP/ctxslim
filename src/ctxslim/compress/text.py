"""Generic text fallback: head + tail with an explicit elision marker.

Prose keeps a generous window. Unbroken blobs (minified bundles, encoded
dumps — very long lines with no real structure) get a much tighter budget:
their bodies tokenize expensively and carry nothing readable, and the store
keeps the full original anyway.
"""

HEAD_LINES = 60
TAIL_LINES = 20
HEAD_CHARS = 3000
TAIL_CHARS = 1500
BLOB_HEAD_CHARS = 800
BLOB_TAIL_CHARS = 200
BLOB_AVG_LINE = 2000
MAX_LINE_CHARS = 500


def compress_text(text: str) -> str:
    lines = text.splitlines()
    if len(lines) > HEAD_LINES + TAIL_LINES + 5:
        head = [_clip(line) for line in lines[:HEAD_LINES]]
        tail = [_clip(line) for line in lines[-TAIL_LINES:]]
        omitted_lines = len(lines) - HEAD_LINES - TAIL_LINES
        omitted_chars = max(
            0,
            len(text)
            - sum(len(line) + 1 for line in lines[:HEAD_LINES])
            - sum(len(line) + 1 for line in lines[-TAIL_LINES:]),
        )
        return (
            "\n".join(head)
            + f"\n[… {omitted_lines:,} lines / ~{omitted_chars:,} chars omitted …]\n"
            + "\n".join(tail)
        )
    # Few lines but huge content: char-based elision. Structureless blobs
    # (minified/encoded single-liners) get a tight budget.
    if len(text) / max(1, len(lines)) >= BLOB_AVG_LINE:
        head_chars, tail_chars = BLOB_HEAD_CHARS, BLOB_TAIL_CHARS
    else:
        head_chars, tail_chars = HEAD_CHARS, TAIL_CHARS
    omitted = len(text) - head_chars - tail_chars
    return (
        text[:head_chars]
        + f"\n[… {omitted:,} chars omitted …]\n"
        + text[-tail_chars:]
    )


def _clip(line: str) -> str:
    if len(line) > MAX_LINE_CHARS:
        return line[:MAX_LINE_CHARS] + f"… [{len(line) - MAX_LINE_CHARS} more chars]"
    return line
