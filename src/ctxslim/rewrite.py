"""The rewrite pipeline behind the PostToolUse hook.

Per text field (stdout, stderr, output, text, content blocks):

1. below the dedup floor → untouched, not stored
2. byte-identical to output this conversation already holds → one-line reference
3. near-identical to the previous output of the same invocation → unified diff
4. otherwise → content-aware digest (see `compress`)
5. passed through but stored, so a later rerun can be diffed

Kept apart from `hook` so that the common case — a small output with nothing
to do — never pays for importing any of this.
"""

import hashlib
import json
import os
import re
import shlex
import shutil
import sys
import time

from . import dedup, store
from .compress import MIN_SAVINGS, Compressed, budget, compress, render, threshold
from .hook import DIFF_FLOOR, TEXT_KEYS

DEFAULT_REF_WINDOW = 1800  # s; how far back to reference without lifecycle hooks
BASH_READBACK_DEFAULT = 30000
READBACK_BUDGET = 1500  # the harness previews only ~2,000 chars of oversized output

# Never compress the output of slim's own retrieval commands, or the original
# would stay unreachable. Matches `slim get …` by name, by any path, and by a
# shell-quoted path (an install directory with a space in it).
_SLIM_CMD = re.compile(
    r"(?:^|[\s;&|(`])"
    r"(?:([\"'])[^\"']*[/\\]slim(?:\.exe)?\1|(?:[^\s;&|]*[/\\])?slim(?:\.exe)?)\s+"
    r"(?:get|grep|lines|ls|clean|stats|doctor|hooks)\b"
    r"|-m\s+ctxslim\b"
)
_PATH_KEYS = ("file_path", "path", "filepath", "filename", "file", "uri", "url")
# Tools whose exact output the model needs verbatim (to construct edits): never
# rewritten, even if the hook is registered for every tool.
_EXACT_TOOLS = frozenset({"Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "NotebookRead"})


def rewrite(payload: dict, session: str) -> dict | None:
    if payload.get("tool_name") in _EXACT_TOOLS or _is_slim_invocation(payload):
        return None
    ctx = _Context(payload, session)
    updated = _transform(payload.get("tool_response"), ctx)
    if ctx.stored:
        store.maybe_clean()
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


class _Context:
    """Everything one hook call knows about where its output is going."""

    def __init__(self, payload: dict, session: str):
        self.session = session
        # A subagent has its own context window: what the parent (or a sibling)
        # was shown is not something this agent can be referred back to.
        self.agent = str(payload.get("agent_id") or "")
        self.tool = str(payload.get("tool_name") or "")
        self.source = _source(payload)
        self.hint = _hint(payload)
        self.input_key = _input_key(payload)
        self.stored = False
        self._events: list | None = None
        self._slim: str | None = None

    @property
    def slim(self) -> str:
        if self._slim is None:
            self._slim = slim_command()
        return self._slim

    def events(self) -> list:
        """What this agent has been shown and can still see, oldest first."""
        if self._events is None:
            epoch, lifecycle = store.session_state(self.session)
            # Without lifecycle hooks a compaction is invisible to us, so only
            # recent output is assumed to still be in context.
            since = epoch if lifecycle else max(epoch, time.time() - _ref_window())
            self._events = [
                e for e in store.session_events(self.session, since)
                if e.get("a", "") == self.agent
            ]
        return self._events

    def record(self, key: str, sid: str, sha: str, depth: int, rep: str, o: int, c: int) -> None:
        event = {"a": self.agent, "k": key, "id": sid, "sha": sha, "d": depth,
                 "rep": rep, "src": self.source[:80], "o": o, "c": c}
        store.record(self.session, event)
        self.stored = True
        if self._events is not None:
            self._events.append({"t": time.time(), **event})

    def readback(self, text: str) -> tuple[int | None, str]:
        """Bash output at the harness's read-back ceiling is a truncated window:
        Claude Code saves the complete output to a file and previews only the
        start of what we return, so the digest must be short and say so."""
        if self.tool != "Bash":
            return None, ""
        n = len(text)
        # Claude Code cuts the read-back at exactly its limit. The limit can
        # also be raised in settings, which a hook cannot see — but limits are
        # round numbers, and a complete output almost never is.
        at_limit = n == _env_int("BASH_MAX_OUTPUT_LENGTH", BASH_READBACK_DEFAULT) or (
            n >= BASH_READBACK_DEFAULT and n % 1000 == 0
        )
        if not at_limit:
            return None, ""
        return READBACK_BUDGET, (
            f"NOTE: {n:,} chars is exactly an output limit, so this is probably a cut-off "
            "read-back window, not the complete output; if the harness saved the full "
            "output to a file, that file has the rest"
        )


def _transform(response, ctx: _Context):
    if isinstance(response, str):
        return _compress_str(response, ctx, "text")
    if isinstance(response, dict):
        if response.get("isImage"):
            return None
        updated = None
        for key in TEXT_KEYS:
            value = response.get(key)
            new = None
            if isinstance(value, str):
                new = _compress_str(value, ctx, key)
            elif isinstance(value, list) and key == "content":
                new = _transform_blocks(value, ctx)
            if new is not None:
                updated = dict(response) if updated is None else updated
                updated[key] = new
        return updated
    if isinstance(response, list):
        return _transform_blocks(response, ctx)
    return None


def _transform_blocks(blocks: list, ctx: _Context):
    changed = False
    out = []
    for idx, block in enumerate(blocks):
        if (
            isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        ):
            new = _compress_str(block["text"], ctx, f"block{idx}")
            if new is not None:
                block = {**block, "text": new}
                changed = True
        out.append(block)
    return out if changed else None


def _compress_str(text: str, ctx: _Context, field: str) -> str | None:
    n = len(text)
    if n < DIFF_FLOOR:
        return None
    key = f"{ctx.input_key}/{field}"
    sha = store.digest(text)
    limit, note = ctx.readback(text)
    if limit is not None:
        # A truncated window says nothing about the rest of the output: two
        # runs can share their first 30k chars and differ afterwards. Never
        # call it "identical" or diff it — always digest, and never use it as
        # a base for a later comparison.
        comp = compress(text, hint=ctx.hint, limit=limit)
        if comp is None:
            return None
        sid = store.save(text, ctx.source, comp.strategy, sha)
        out = render(comp, sid, ctx.slim, note)
        ctx.record("", sid, "", 0, comp.strategy, n, len(out))
        return out
    events = ctx.events()

    # Exact repeat of something this agent was already shown and still holds.
    if n > threshold():
        prior = next((e for e in reversed(events) if e.get("sha") == sha), None)
        if prior is not None:
            sid = store.save(text, ctx.source, "dup", sha)
            out = dedup.duplicate_ref(sid, n, str(prior.get("src", "")), ctx.slim)
            ctx.record(key, sid, sha, int(prior.get("d", 0)), "dup", n, len(out))
            return out

    comp = compress(text, hint=ctx.hint)

    prev = next((e for e in reversed(events) if e.get("k") == key), None)
    if prev is not None and prev.get("sha") == sha:
        # Unchanged since the previous run (too small for a reference): a diff
        # against some older run would report changes that did not just happen.
        prev = None
    if prev is not None and int(prev.get("d", 0)) < dedup.MAX_CHAIN:
        diff = _rerun_diff(text, comp, prev)
        if diff is not None:
            sid = store.save(text, ctx.source, "rerun", sha)
            out = dedup.diff_header(str(prev["id"]), sid, n, ctx.slim) + "\n" + diff
            ctx.record(key, sid, sha, int(prev.get("d", 0)) + 1, "rerun", n, len(out))
            return out

    if comp is None:
        # Pass through, but keep the original as a future diff base.
        sid = store.save(text, ctx.source, "raw", sha)
        ctx.record(key, sid, sha, 0, "raw", n, n)
        return None

    sid = store.save(text, ctx.source, comp.strategy, sha)
    out = render(comp, sid, ctx.slim)
    ctx.record(key, sid, sha, 0, comp.strategy, n, len(out))
    return out


def _rerun_diff(text: str, comp: Compressed | None, prev: dict) -> str | None:
    """Diff against the previous output of this invocation, if clearly smaller
    than the alternative (the digest, or the full text when it would pass
    through)."""
    try:
        prev_text = store.load(str(prev.get("id", "")))
    except (ValueError, FileNotFoundError, OSError):
        return None
    diff = dedup.try_diff(prev_text, text)
    if diff is None:
        return None
    alternative = len(comp.body) if comp is not None else len(text)
    # Clearly smaller than the alternative — or simply small: a short exact
    # diff says more about a rerun than an equally short digest of its state.
    allowed = max(alternative * dedup.DIFF_MAX_FRACTION,
                  min(dedup.SMALL_DIFF, alternative * 2))
    if len(diff) > allowed:
        return None
    if len(diff) + 200 > len(text) * (1 - MIN_SAVINGS):
        return None
    if len(diff) > budget() * 1.5:
        return None
    return diff


def slim_command() -> str:
    """How the model should invoke retrieval. `slim` when that resolves to this
    tool on PATH; otherwise an absolute invocation, so a digest never points
    at a command that does not exist (or at an unrelated tool named slim)."""
    found = shutil.which("slim")
    if found:
        try:
            with open(found, "rb") as fh:
                if b"ctxslim" in fh.read(2048):
                    return "slim"
        except OSError:
            pass
    exe = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else ""
    if os.path.basename(exe).startswith("slim") and os.access(exe, os.X_OK):
        return shlex.quote(exe)
    return f"{shlex.quote(sys.executable)} -m ctxslim"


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


def _hint(payload: dict) -> str:
    """The command, or `file:<path>` for tools that take a file argument."""
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, dict):
        command = tool_input.get("command")
        if isinstance(command, str):
            return command
        for key in _PATH_KEYS:
            value = tool_input.get(key)
            if isinstance(value, str) and value:
                return f"file:{value}"
    return ""


def _input_key(payload: dict) -> str:
    """Identity of an invocation, for "the same command as before". For Bash
    that is the command alone: its `description` is free text the model words
    differently each time, and would make every rerun look like a new command."""
    tool, tool_input = payload.get("tool_name"), payload.get("tool_input")
    if tool == "Bash" and isinstance(tool_input, dict) and isinstance(tool_input.get("command"), str):
        tool_input = {"command": tool_input["command"]}
    raw = json.dumps({"tool": tool, "input": tool_input}, sort_keys=True, default=str)
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _ref_window() -> int:
    return _env_int("CTXSLIM_REF_WINDOW", DEFAULT_REF_WINDOW)
