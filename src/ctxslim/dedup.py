"""Same-session duplicate handling: exact-repeat references and near-repeat diffs.

Agent loops rerun the same commands constantly (test after a fix, poll a
status, re-list files). The store's content-hash ids make repeats cheap to
detect locally:

- byte-identical repeat → a one-line reference to what the model already saw
  in this session;
- near-repeat of the same invocation → a unified diff against the previous
  output, which is usually exactly the question the model is asking ("what
  changed since the last run?").

Both are only used within one session, so the referenced content is always
already in the conversation. Full originals stay retrievable by id.
"""

import difflib

MAX_DIFF_CHARS = 2_000_000
MAX_DIFF_LINES = 50_000
DIFF_CONTEXT = 2
DIFF_MAX_FRACTION = 0.6  # diff must be well below the digest it replaces
MAX_LINE_CHARS = 500


def duplicate_ref(sid: str, chars: int) -> str:
    return (
        f"[ctxslim: output identical to an earlier result in this session "
        f"({chars:,} chars, unchanged) — full: slim get {sid}]"
    )


def diff_header(prev_sid: str) -> str:
    return (
        f"[ctxslim: same command as before — showing changes vs previous "
        f"output (slim get {prev_sid})]"
    )


def try_diff(prev_text: str, cur_text: str) -> str | None:
    """Unified diff between two outputs, or None when not worth attempting."""
    if len(prev_text) > MAX_DIFF_CHARS or len(cur_text) > MAX_DIFF_CHARS:
        return None
    prev_lines = prev_text.splitlines()
    cur_lines = cur_text.splitlines()
    if len(prev_lines) > MAX_DIFF_LINES or len(cur_lines) > MAX_DIFF_LINES:
        return None
    diff = list(
        difflib.unified_diff(
            prev_lines,
            cur_lines,
            fromfile="previous",
            tofile="current",
            n=DIFF_CONTEXT,
            lineterm="",
        )
    )
    if not diff:
        return None
    return "\n".join(_clip(line) for line in diff)


def _clip(line: str) -> str:
    if len(line) > MAX_LINE_CHARS:
        return line[:MAX_LINE_CHARS] + f"… [{len(line) - MAX_LINE_CHARS} more chars]"
    return line
