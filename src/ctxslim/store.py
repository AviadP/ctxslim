"""Local store for original (pre-compression) outputs, with TTL cleanup.

IDs are content hashes: the same output always maps to the same id. That makes
digests deterministic (identical tool output produces a byte-identical context
block, which keeps Anthropic prompt-cache prefixes stable) and lets the hook
recognize exact repeats and near-repeats within a session.
"""

import hashlib
import json
import os
import re
import time
from pathlib import Path

DEFAULT_TTL_SECONDS = 24 * 3600
_ID_RE = re.compile(r"^[0-9a-f]{8}$")


def store_dir() -> Path:
    d = Path(os.environ.get("CTXSLIM_STORE", "~/.ctxslim/store")).expanduser()
    d.mkdir(parents=True, exist_ok=True)
    return d


def ttl_seconds() -> int:
    try:
        return int(os.environ.get("CTXSLIM_TTL", DEFAULT_TTL_SECONDS))
    except ValueError:
        return DEFAULT_TTL_SECONDS


def content_id(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "surrogatepass")).hexdigest()[:8]


def save(
    text: str,
    source: str,
    strategy: str,
    session: str = "",
    input_key: str = "",
    digested: bool = True,
) -> str:
    """Store text under its content id. Re-saving identical content refreshes
    the entry's timestamp (and upgrades digested=False to True)."""
    sid = content_id(text)
    d = store_dir()
    (d / f"{sid}.txt").write_text(text, encoding="utf-8")
    meta_path = d / f"{sid}.json"
    digested_flag = digested
    if meta_path.exists():
        try:
            digested_flag = digested or bool(
                json.loads(meta_path.read_text(encoding="utf-8")).get("digested")
            )
        except (json.JSONDecodeError, OSError):
            pass
    meta = {
        "id": sid,
        "ts": time.time(),
        "source": source[:120],
        "chars": len(text),
        "strategy": strategy,
        "session": session[:64],
        "input_key": input_key,
        "digested": digested_flag,
    }
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    return sid


def load(sid: str) -> str:
    _validate(sid)
    path = store_dir() / f"{sid}.txt"
    if not path.exists():
        raise FileNotFoundError(
            f"no stored output with id '{sid}' (expired or never existed; see `slim ls`)"
        )
    return path.read_text(encoding="utf-8")


def list_entries() -> list[dict]:
    entries = []
    for meta_path in store_dir().glob("*.json"):
        try:
            entries.append(json.loads(meta_path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            continue
    return sorted(entries, key=lambda e: e.get("ts", 0), reverse=True)


def find_session_entry(sid: str, session: str) -> dict | None:
    """Meta for this exact content if it was already seen in this session."""
    if not session:
        return None
    path = store_dir() / f"{sid}.json"
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    return meta if meta.get("session") == session else None


def find_previous(session: str, input_key: str, exclude_sid: str) -> dict | None:
    """Most recent entry from the same session and same tool invocation."""
    if not session or not input_key:
        return None
    best = None
    for meta in list_entries():
        if (
            meta.get("session") == session
            and meta.get("input_key") == input_key
            and meta.get("id") != exclude_sid
        ):
            if best is None or meta.get("ts", 0) > best.get("ts", 0):
                best = meta
    return best


def clean(ttl: int | None = None) -> int:
    """Delete entries older than the TTL. Returns number of files removed."""
    ttl = ttl_seconds() if ttl is None else ttl
    now = time.time()
    removed = 0
    for path in store_dir().iterdir():
        try:
            if now - path.stat().st_mtime > ttl:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def _validate(sid: str) -> None:
    if not _ID_RE.match(sid):
        raise ValueError(f"invalid id '{sid}' (expected 8 hex chars)")
