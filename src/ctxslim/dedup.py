"""Repeat handling: exact-repeat references and near-repeat diffs.

Agent loops rerun the same commands constantly (test after a fix, poll a
status, re-list files). Content-hash ids make repeats cheap to detect locally:

- byte-identical repeat → a one-line reference to what the model already saw;
- near-repeat of the same invocation → a unified diff against the previous
  output, which is usually exactly the question being asked ("what changed
  since the last run?").

Both are only valid while the earlier output is still in the model's context,
so the scope is deliberately narrow: same session, same agent (a subagent has
its own context), and newer than the last context reset (compaction or
/clear). Diff chains are capped so the model never has to compose more than a
few diffs to know the current state. Full originals stay retrievable by id.
"""

MAX_DIFF_CHARS = 600_000
MAX_DIFF_LINES = 8_000  # difflib on 40k near-identical lines takes seconds
DIFF_CONTEXT = 2
DIFF_MAX_FRACTION = 0.6  # a diff must be well below the digest it replaces
SMALL_DIFF = 800  # …unless it is small in absolute terms
MAX_CHAIN = 3  # consecutive diffs before a full digest is shown again
MAX_LINE_CHARS = 500


def duplicate_ref(sid: str, chars: int, source: str, slim: str = "slim") -> str:
    of = f" of `{source}`" if source else ""
    return (
        f"[ctxslim: output identical to an earlier result{of} in this "
        f"conversation ({chars:,} chars, unchanged) · full: {slim} get {sid}]"
    )


def diff_header(prev_sid: str, sid: str, chars: int, slim: str = "slim") -> str:
    return (
        f"[ctxslim: same command as before — changes vs its previous output "
        f"({slim} get {prev_sid}); unchanged lines omitted · full new output "
        f"({chars:,} chars): {slim} get {sid}]"
    )


def try_diff(prev_text: str, cur_text: str) -> str | None:
    """Unified diff between two outputs, or None when not worth attempting."""
    if len(prev_text) > MAX_DIFF_CHARS or len(cur_text) > MAX_DIFF_CHARS:
        return None
    prev_lines = prev_text.split("\n")
    cur_lines = cur_text.split("\n")
    if len(prev_lines) > MAX_DIFF_LINES or len(cur_lines) > MAX_DIFF_LINES:
        return None
    # cheap reject: outputs sharing few lines would produce a diff larger than
    # either of them, after paying for the full alignment
    shared = len(set(prev_lines) & set(cur_lines))
    if shared < 0.5 * min(len(set(prev_lines)), len(set(cur_lines))):
        return None
    import difflib  # deferred: only reruns pay for the import

    diff = list(
        difflib.unified_diff(
            prev_lines, cur_lines, fromfile="previous", tofile="current",
            n=DIFF_CONTEXT, lineterm="",
        )
    )
    if not diff:
        return None
    return "\n".join(_clip(line) for line in diff)


def _clip(line: str) -> str:
    if len(line) > MAX_LINE_CHARS:
        return line[:MAX_LINE_CHARS] + f"… [+{len(line) - MAX_LINE_CHARS} chars]"
    return line
