"""Content detection, dispatch, budget gating, and header rendering.

One knob bounds every digest: the budget (default = the pass-through
threshold). A digest never costs more than an output small enough to pass
through untouched, and whenever a lossless re-encoding of the whole output
fits the budget, nothing is omitted at all.
"""

import json
import os
from dataclasses import dataclass

from . import grouped, jsonlike, logs, patch, text as textmod
from .common import density_scale, split_lines, strip_control

DEFAULT_THRESHOLD = 4000
MIN_SAVINGS = 0.20  # skip compression unless it saves at least this fraction
MIN_LINES = 30  # below this, text is treated by size rather than by line structure


@dataclass
class Compressed:
    body: str
    strategy: str
    original_chars: int
    lossless: bool = False


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def threshold() -> int:
    return _env_int("CTXSLIM_THRESHOLD", DEFAULT_THRESHOLD)


def budget() -> int:
    return max(400, _env_int("CTXSLIM_BUDGET", threshold()))


def compress(text: str, hint: str = "", limit: int | None = None) -> Compressed | None:
    """Compress text, or return None if it should pass through untouched.

    `hint` is the command (or `file:<path>`) that produced the text; `limit`
    overrides the digest budget for callers that know less will be shown.
    """
    if len(text) <= threshold():
        return None
    cleaned = strip_control(text)
    # `full` bounds a lossless re-encoding (never more chars than a pass-through
    # would be allowed); `cap` bounds sampled digests and shrinks for
    # token-dense content, so every digest costs roughly the same tokens.
    full = min(limit, budget()) if limit else budget()
    cap = int(full * density_scale(cleaned))
    if len(cleaned) <= full and len(cleaned) <= len(text) * (1 - MIN_SAVINGS):
        # only terminal noise (colour codes, progress redraws) made it large
        return Compressed(cleaned, "clean", len(text))
    try:
        body, strategy, lossless = _dispatch(cleaned, hint, cap, full)
    except Exception:
        # A strategy bug must never cost the user their output: degrade to the
        # plainest digest. (CTXSLIM_DEBUG=1 re-raises, for tests.)
        if os.environ.get("CTXSLIM_DEBUG"):
            raise
        body, strategy, lossless = textmod.compress_chars(cleaned, 1, cap), "blob", False
    hard = int(cap * 1.5) + 200
    if len(body) > hard and not lossless:  # could not get under the budget: cut, visibly
        cut = body.rfind("\n", 0, hard)
        body = body[: cut if cut > hard // 2 else hard] + "\n[… digest cut at the size budget …]"
        lossless = False
    if len(body) > len(text) * (1 - MIN_SAVINGS):
        if len(cleaned) <= len(text) * (1 - MIN_SAVINGS) and len(cleaned) <= hard:
            # nothing to restructure, but the control-sequence noise alone was worth removing
            return Compressed(cleaned, "clean", len(text))
        return None
    return Compressed(body=body, strategy=strategy, original_chars=len(text), lossless=lossless)


def header(comp: Compressed, store_id: str, slim: str = "slim", note: str = "") -> str:
    """First line of every digest: what this is and how to get the rest."""
    sizes = f"{comp.original_chars:,}→{len(comp.body):,} chars"
    if comp.strategy == "clean":
        line = (f"[ctxslim: colour codes and progress redraws removed, {sizes}; the text "
                f"below is otherwise complete · original: {slim} get {store_id}")
    elif comp.lossless:
        line = (f"[ctxslim: re-encoded {sizes}, nothing omitted · "
                f"original: {slim} get {store_id}")
    else:
        line = (f"[ctxslim digest {sizes} · full: {slim} get {store_id} · "
                f"{slim} grep {store_id} <regex> · {slim} lines {store_id} A-B")
    return line + (f" · {note}" if note else "") + "]"


def render(comp: Compressed, store_id: str, slim: str = "slim", note: str = "") -> str:
    return header(comp, store_id, slim, note) + "\n" + comp.body


def _dispatch(text: str, hint: str, cap: int, full: int) -> tuple[str, str, bool]:
    obj = _try_json(text)
    if obj is not None:
        body, lossless = jsonlike.compress_json(obj, cap, full)
        return body, "json", lossless

    if text.lstrip()[:1] in ("{", "["):
        # JSON cut off by an output limit (a 30k read-back of `kubectl -o json`)
        # is still JSON up to its last complete element.
        repaired = jsonlike.repair_truncated(text)
        if repaired and repaired[1] >= 0.8 * len(text):
            body, _ = jsonlike.compress_json(repaired[0], cap - 90)
            note = (f"[input is a JSON document cut off after {repaired[1]:,} of {len(text):,} "
                    "chars; digest covers its complete elements]")
            return note + "\n" + body, "json", False

    lines = split_lines(text)
    n = len(lines)
    if n < MIN_LINES:
        return textmod.compress_chars(text, n, cap), "blob", False

    parsed = jsonlike.parse_ndjson(lines)
    if parsed:
        result = jsonlike.compress_ndjson(parsed, cap, full)
        if result:
            return result[0], "jsonl", result[1]

    if patch.looks_like_diff(lines):
        return patch.compress_diff(lines, cap), "patch", False

    matches = grouped.parse_matches(lines)
    if matches:
        body, lossless = grouped.compress_matches(matches, cap, full)
        return body, "matches", lossless

    paths = grouped.parse_paths(lines)
    if paths:
        body, lossless = grouped.compress_paths(paths, cap, full)
        return body, "paths", lossless

    delim = textmod.parse_delimited(lines)
    if delim:
        return textmod.compress_delimited(lines, delim, cap), "table", False

    evidence = logs.log_evidence(lines)
    kind = textmod.hint_kind(hint)
    if kind in ("code", "markdown", "config") and evidence < 0.3:
        return textmod.compress_outline(lines, cap, kind), kind, False
    if evidence < 0.3 and kind != "log":
        sniffed = textmod.sniff_file_kind(lines)
        if sniffed:
            # Guessed from the content, not named by a file: it may still be
            # command output, so error lines are kept alongside the outline.
            # (In source code those words are vocabulary, and the bar for
            # calling something code is high.)
            body = textmod.compress_outline(lines, cap, sniffed, keep_errors=sniffed != "code")
            return body, sniffed, False

    if len(text) / n >= textmod.BLOB_AVG_LINE:
        return textmod.compress_chars(text, n, cap), "blob", False

    exact = logs.collapse_exact(lines)
    if len(exact) <= full:
        return exact, "log", True
    if evidence >= 0.3 or kind == "log" or logs.repetition(lines) >= logs.MIN_PATTERN_COVERAGE:
        return logs.compress_logs(lines, cap), "log", False
    return textmod.compress_window(lines, cap), "text", False


def _try_json(text: str):
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return None
    try:
        return json.loads(stripped)
    except (json.JSONDecodeError, RecursionError):
        return None
