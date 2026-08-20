"""Claude Code PostToolUse adapter.

Reads the hook payload on stdin; if the tool response carries large text
bodies, emits `hookSpecificOutput.updatedToolOutput` JSON with compressed
versions. Fail-open: on any error, exit 0 with no output so Claude Code uses
the original response untouched.

Pipeline per text field (stdout, stderr, output, text, content blocks):

1. below the dedup floor → untouched, not stored
2. byte-identical to output already seen in this session → one-line reference
3. near-identical to the previous output of the same invocation → unified diff
4. otherwise → strategy compression (json / log / text)
5. still stored silently when passed through, so a later rerun can diff

Originals are always saved to the store before a rewrite is emitted.
"""

import hashlib
import json
import re
import sys

from . import dedup, store
from .compress import MIN_SAVINGS, Compressed, compress, footer, threshold

DIFF_FLOOR = 1500  # below this, outputs are never stored or rewritten

# Never compress the output of slim's own retrieval commands, or retrieval
# would be re-compressed and the original would stay unreachable.
_SLIM_CMD = re.compile(r"(^|[;&|]\s*|\s)(slim|python3? -m ctxslim)\s")


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        result = process(payload)
        if result is not None:
            json.dump(result, sys.stdout)
    except Exception:
        pass
    return 0


def process(payload: dict) -> dict | None:
    if _is_slim_invocation(payload):
        return None
    session = str(payload.get("session_id") or "")
    source = _source(payload)
    input_key = _input_key(payload)
    updated = _transform(payload.get("tool_response"), source, session, input_key)
    if updated is None:
        return None
    return {
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "updatedToolOutput": updated,
        }
    }


def _is_slim_invocation(payload: dict) -> bool:
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, dict):
        command = tool_input.get("command")
        if isinstance(command, str) and _SLIM_CMD.search(command):
            return True
    return False


def _transform(response, source: str, session: str, input_key: str):
    if isinstance(response, str):
        return _compress_str(response, source, session, f"{input_key}/text")
    if isinstance(response, dict):
        updated = None
        for key in ("stdout", "stderr", "output", "text"):
            value = response.get(key)
            if isinstance(value, str):
                new = _compress_str(value, source, session, f"{input_key}/{key}")
                if new is not None:
                    updated = dict(response) if updated is None else updated
                    updated[key] = new
        return updated
    if isinstance(response, list):
        changed = False
        blocks = []
        for idx, block in enumerate(response):
            if (
                isinstance(block, dict)
                and block.get("type") == "text"
                and isinstance(block.get("text"), str)
            ):
                new = _compress_str(
                    block["text"], source, session, f"{input_key}/block{idx}"
                )
                if new is not None:
                    block = {**block, "text": new}
                    changed = True
            blocks.append(block)
        return blocks if changed else None
    return None


def _compress_str(text: str, source: str, session: str, input_key: str) -> str | None:
    n = len(text)
    if n < DIFF_FLOOR:
        return None
    sid = store.content_id(text)

    # Exact repeat of something the model already saw in this session.
    if n > threshold() and store.find_session_entry(sid, session) is not None:
        store.save(text, source=source, strategy="dup", session=session,
                   input_key=input_key)
        return dedup.duplicate_ref(sid, n)

    comp = compress(text)
    diffed = _try_diff_rewrite(text, sid, comp, session, input_key)
    if diffed is not None:
        store.save(text, source=source, strategy="diff", session=session,
                   input_key=input_key)
        return diffed

    if comp is None:
        # Pass through, but keep the original as a future diff base.
        store.save(text, source=source, strategy="raw", session=session,
                   input_key=input_key, digested=False)
        return None

    store.save(text, source=source, strategy=comp.strategy, session=session,
               input_key=input_key)
    return comp.body + "\n\n" + footer(comp, sid)


def _try_diff_rewrite(
    text: str, sid: str, comp: Compressed | None, session: str, input_key: str
) -> str | None:
    prev = store.find_previous(session, input_key, exclude_sid=sid)
    if prev is None:
        return None
    try:
        prev_text = store.load(prev["id"])
    except (ValueError, FileNotFoundError, OSError):
        return None
    diff = dedup.try_diff(prev_text, text)
    if diff is None:
        return None
    alternative = len(comp.body) if comp is not None else len(text)
    if len(diff) > alternative * dedup.DIFF_MAX_FRACTION:
        return None
    body = dedup.diff_header(prev["id"]) + "\n" + diff
    if len(body) > len(text) * (1 - MIN_SAVINGS):
        return None
    wrapped = Compressed(body=body, strategy="diff", original_chars=len(text))
    return body + "\n\n" + footer(wrapped, sid)


def _source(payload: dict) -> str:
    name = payload.get("tool_name", "?")
    agent_type = payload.get("agent_type")
    prefix = f"[{agent_type}] " if agent_type else ""
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, dict):
        command = tool_input.get("command")
        if isinstance(command, str):
            return f"{prefix}{name}: {command[:100]}"
    return f"{prefix}{name}"


def _input_key(payload: dict) -> str:
    raw = json.dumps(
        {"tool": payload.get("tool_name"), "input": payload.get("tool_input")},
        sort_keys=True,
        default=str,
    )
    return hashlib.sha1(raw.encode()).hexdigest()[:12]
