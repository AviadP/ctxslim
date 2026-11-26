"""Claude Code hook adapter (PostToolUse, plus optional lifecycle events).

PostToolUse: reads the hook payload on stdin; if the tool response carries
large text, emits `hookSpecificOutput.updatedToolOutput` with the same shape
and compressed text fields (see `rewrite`). Fail-open: on any error, exit 0
with no output so Claude Code uses the original response untouched.

SessionStart / PostCompact (optional registrations of the same command) tell
ctxslim when the conversation's context was reset, so references never point
at output that has been compacted away. They print nothing.

Only successful tool calls reach this hook: a failed call (e.g. a non-zero
exit code) is delivered by Claude Code as-is and cannot be rewritten.

This module runs after every tool call, so it imports nothing beyond `json`
until there is actually something large to rewrite.
"""

import json
import sys

DIFF_FLOOR = 1500  # below this, outputs are never stored or rewritten
TEXT_KEYS = ("stdout", "stderr", "output", "text", "content", "result")


def main() -> int:
    try:
        payload = json.loads(sys.stdin.buffer.read())
        result = process(payload)
        if result is not None:
            json.dump(result, sys.stdout)  # ASCII-escaped: safe in any locale
    except Exception:
        pass
    return 0


def process(payload: dict) -> dict | None:
    if not isinstance(payload, dict):
        return None
    event = payload.get("hook_event_name") or "PostToolUse"
    session = str(payload.get("session_id") or "")
    if event in ("SessionStart", "PreCompact", "PostCompact"):
        from . import store

        # /clear and compaction empty the context: nothing shown before now
        # can be referenced any more. Startup/resume just prove hooks are live.
        reset = event != "SessionStart" or payload.get("source") in ("clear", "compact")
        store.mark_epoch(session, reset=reset)
        return None
    if event != "PostToolUse" or not _has_large_text(payload.get("tool_response")):
        return None
    from .rewrite import rewrite

    return rewrite(payload, session)


def _has_large_text(response) -> bool:
    """Cheap pre-check, so a small output costs no imports at all."""
    if isinstance(response, str):
        return len(response) >= DIFF_FLOOR
    if isinstance(response, dict):
        return any(_has_large_text(response.get(key)) for key in TEXT_KEYS)
    if isinstance(response, list):
        return any(
            isinstance(block, dict) and isinstance(block.get("text"), str)
            and len(block["text"]) >= DIFF_FLOOR
            for block in response
        )
    return False
