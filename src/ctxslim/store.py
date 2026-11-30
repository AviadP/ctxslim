"""Local store for original (pre-compression) outputs, with TTL cleanup.

Layout under the store directory (private: 0700 / 0600):

    <id>.txt, <id>.json          original text + metadata, keyed by content hash
    sessions/<key>.jsonl         append-only log of what each session was shown
    sessions/<key>.epoch         when that session's context was last reset

IDs are content hashes: the same output always maps to the same id, so digests
are byte-stable (which keeps provider prompt-cache prefixes reusable) and
repeats are detectable. A short id is extended on the rare prefix collision,
and repeat detection compares full hashes — a collision can never return the
wrong content or a false "identical".

All writes are atomic (temp file + rename) or single O_APPEND writes: hooks for
parallel tool calls run concurrently.
"""

import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

DEFAULT_TTL_SECONDS = 24 * 3600
CLEAN_INTERVAL = 3600
_ID_RE = re.compile(r"^[0-9a-f]{8,32}$")
_ENC = {"encoding": "utf-8", "errors": "surrogatepass"}


def store_dir() -> Path:
    d = Path(os.environ.get("CTXSLIM_STORE", "~/.ctxslim/store")).expanduser()
    _private_dir(d)
    return d


def _private_dir(d: Path) -> None:
    """Create if needed, and make owner-only — also when an older version
    (or a permissive umask) left it world-listable."""
    d.mkdir(parents=True, exist_ok=True)
    try:
        if d.stat().st_mode & 0o077:
            os.chmod(d, 0o700)
    except OSError:
        pass


def _sessions_dir() -> Path:
    d = store_dir() / "sessions"
    _private_dir(d)
    return d


def ttl_seconds() -> int:
    try:
        return int(os.environ.get("CTXSLIM_TTL", DEFAULT_TTL_SECONDS))
    except ValueError:
        return DEFAULT_TTL_SECONDS


def digest(text: str) -> str:
    return hashlib.sha256(text.encode(**_ENC)).hexdigest()


def _write_atomic(path: Path, data: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", **_ENC, newline="") as fh:
            fh.write(data)
        os.replace(tmp, path)  # mkstemp creates the file 0600
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_meta(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def save(text: str, source: str, strategy: str, sha: str | None = None) -> str:
    """Store text under its content id and return the id. Saving the same
    content again refreshes its timestamp."""
    sha = sha or digest(text)
    d = store_dir()
    for width in (8, 12, 16, 24, 32):
        sid = sha[:width]
        meta = _read_meta(d / f"{sid}.json")
        if meta is None or meta.get("sha", sha) == sha:
            break
    _write_atomic(d / f"{sid}.txt", text)
    _write_atomic(
        d / f"{sid}.json",
        json.dumps({
            "id": sid,
            "sha": sha,
            "ts": time.time(),
            "source": source[:120],
            "chars": len(text),
            "strategy": strategy,
        }),
    )
    return sid


def load(sid: str) -> str:
    _validate(sid)
    path = store_dir() / f"{sid}.txt"
    if not path.exists():
        raise FileNotFoundError(
            f"no stored output with id '{sid}' (expired or never existed; see `slim ls`)"
        )
    with open(path, **_ENC, newline="") as fh:
        return fh.read()


def list_entries() -> list[dict]:
    entries = [m for p in store_dir().glob("*.json") if (m := _read_meta(p))]
    return sorted(entries, key=lambda e: e.get("ts", 0), reverse=True)


def clean(ttl: int | None = None) -> int:
    """Delete entries older than the TTL. Returns number of files removed."""
    ttl = ttl_seconds() if ttl is None else ttl
    now = time.time()
    removed = 0
    root = store_dir()
    for folder in (root, root / "sessions"):
        if not folder.is_dir():
            continue
        for path in folder.iterdir():
            try:
                if path.is_file() and now - path.stat().st_mtime > ttl:
                    path.unlink()
                    removed += 1
            except OSError:
                continue
    return removed


def maybe_clean() -> None:
    """TTL purge at most once per CLEAN_INTERVAL — cheap enough for the hook."""
    marker = store_dir() / ".last-clean"
    try:
        if time.time() - marker.stat().st_mtime < CLEAN_INTERVAL:
            return
    except OSError:
        pass
    try:
        marker.touch()
        clean()
    except OSError:
        pass


# --- per-session view: what has this conversation already been shown? -----------

def _session_key(session: str) -> str:
    return hashlib.sha256(session.encode("utf-8", "replace")).hexdigest()[:20]


def record(session: str, event: dict) -> None:
    """Append one event to the session log (single atomic append)."""
    if not session:
        return
    line = json.dumps({"t": time.time(), **event}, separators=(",", ":")) + "\n"
    path = _sessions_dir() / f"{_session_key(session)}.jsonl"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, line.encode("utf-8"))
    finally:
        os.close(fd)


def session_state(session: str) -> tuple[float, bool]:
    """(epoch, lifecycle): events before `epoch` are no longer in the model's
    context; `lifecycle` is True once this session has reported lifecycle
    events (SessionStart / PostCompact), i.e. the epoch can be trusted."""
    if not session:
        return 0.0, False
    meta = _read_meta(_sessions_dir() / f"{_session_key(session)}.epoch")
    if not meta:
        return 0.0, False
    return float(meta.get("epoch", 0.0)), bool(meta.get("lifecycle"))


def mark_epoch(session: str, reset: bool) -> None:
    """Note a lifecycle event. `reset=True` means the context was cleared or
    compacted: nothing shown before now can be referenced any more."""
    if not session:
        return
    epoch, _ = session_state(session)
    path = _sessions_dir() / f"{_session_key(session)}.epoch"
    _write_atomic(path, json.dumps({"epoch": time.time() if reset else epoch, "lifecycle": True}))


def session_events(session: str, since: float = 0.0) -> list[dict]:
    """Events of this session newer than `since`, oldest first."""
    if not session:
        return []
    path = _sessions_dir() / f"{_session_key(session)}.jsonl"
    events = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue  # a torn concurrent write: skip the line
                if isinstance(event, dict) and event.get("t", 0) > since:
                    events.append(event)
    except OSError:
        return []
    return events


def all_events() -> list[dict]:
    events = []
    folder = store_dir() / "sessions"
    if folder.is_dir():
        for path in folder.glob("*.jsonl"):
            try:
                for line in path.read_text(encoding="utf-8").splitlines():
                    try:
                        events.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
            except OSError:
                continue
    return events


def _validate(sid: str) -> None:
    if not _ID_RE.match(sid):
        raise ValueError(f"invalid id '{sid}' (expected 8+ hex chars)")
