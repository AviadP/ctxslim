import os
import stat
import sys
import time

import pytest

from ctxslim import store


def test_save_load_roundtrip_is_byte_exact():
    for original in (
        "line one\nline two\n  indented\n\nüñïçôdé ✓\n",
        "windows\r\nline endings\r\n",          # must not be normalised on read-back
        "progress 10%\rprogress 100%\rdone\n",  # bare carriage returns too
        "no trailing newline",
        "form\x0cfeed and \x1b[31mansi\x1b[0m",
    ):
        sid = store.save(original, source="test", strategy="text")
        assert store.load(sid) == original


def test_ids_are_content_hashes():
    a = store.save("same payload", source="one", strategy="text")
    b = store.save("same payload", source="two", strategy="text")
    assert a == b and len(a) == 8
    assert store.digest("same payload").startswith(a)
    assert len(list(store.store_dir().glob("*.txt"))) == 1


def test_id_prefix_collision_extends_the_id_instead_of_overwriting():
    text = "the real payload"
    sha = store.digest(text)
    # another output already owns this 8-char prefix
    squatter = store.store_dir() / f"{sha[:8]}"
    squatter.with_suffix(".txt").write_text("someone else's output")
    squatter.with_suffix(".json").write_text('{"id": "%s", "sha": "%s"}' % (sha[:8], "f" * 64))
    sid = store.save(text, source="test", strategy="text")
    assert sid == sha[:12]
    assert store.load(sid) == text
    assert store.load(sha[:8]) == "someone else's output"  # untouched
    assert store.save(text, source="test", strategy="text") == sid  # stable on re-save


def test_invalid_id_rejected():
    for bad in ("../../etc/passwd", "ABCD1234", "abc", "abcd1234/../x"):
        with pytest.raises(ValueError):
            store.load(bad)


def test_missing_id_friendly_error():
    with pytest.raises(FileNotFoundError, match="slim ls"):
        store.load("deadbeef")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_store_is_private():
    sid = store.save("secret-ish tool output", source="test", strategy="text")
    store.record("s1", {"k": "x"})
    d = store.store_dir()
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    for path in (d / f"{sid}.txt", d / f"{sid}.json", *(d / "sessions").iterdir()):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, path


def test_no_temp_files_left_behind():
    store.save("x" * 5000, source="test", strategy="text")
    store.mark_epoch("s1", reset=True)
    leftovers = [p for p in store.store_dir().rglob(".tmp-*")]
    assert leftovers == []


def test_clean_removes_expired_only():
    old_id = store.save("old", source="test", strategy="text")
    new_id = store.save("new", source="test", strategy="text")
    store.record("old-session", {"k": "x"})
    past = time.time() - store.ttl_seconds() - 60
    for suffix in (".txt", ".json"):
        os.utime(store.store_dir() / f"{old_id}{suffix}", (past, past))
    for path in (store.store_dir() / "sessions").iterdir():
        os.utime(path, (past, past))

    assert store.clean() == 3
    assert store.load(new_id) == "new"
    with pytest.raises(FileNotFoundError):
        store.load(old_id)
    assert store.session_events("old-session") == []


def test_maybe_clean_is_rate_limited(monkeypatch):
    calls = []
    monkeypatch.setattr(store, "clean", lambda ttl=None: calls.append(1) or 0)
    store.maybe_clean()
    store.maybe_clean()
    assert calls == [1]


def test_list_entries_sorted_newest_first():
    a = store.save("aaa", source="first", strategy="text")
    time.sleep(0.01)
    b = store.save("bbb", source="second", strategy="log")
    assert [e["id"] for e in store.list_entries()] == [b, a]


def test_session_log_and_epoch():
    assert store.session_events("s1") == []
    assert store.session_state("s1") == (0.0, False)
    store.record("s1", {"k": "a", "id": "11111111"})
    store.record("s1", {"k": "b", "id": "22222222"})
    store.record("s2", {"k": "c", "id": "33333333"})
    assert [e["k"] for e in store.session_events("s1")] == ["a", "b"]
    assert [e["k"] for e in store.session_events("s2")] == ["c"]

    store.mark_epoch("s1", reset=False)  # e.g. SessionStart(startup): hooks are live, nothing reset
    epoch, lifecycle = store.session_state("s1")
    assert lifecycle and epoch == 0.0
    time.sleep(0.01)
    store.mark_epoch("s1", reset=True)  # compaction
    epoch, lifecycle = store.session_state("s1")
    assert lifecycle and epoch > 0
    assert store.session_events("s1", since=epoch) == []
    store.record("s1", {"k": "after"})
    assert [e["k"] for e in store.session_events("s1", since=epoch)] == ["after"]
    assert store.record("", {"k": "ignored"}) is None  # no session, no log


def test_torn_session_log_lines_are_skipped():
    store.record("s1", {"k": "good"})
    path = next((store.store_dir() / "sessions").glob("*.jsonl"))
    with open(path, "a") as fh:
        fh.write('{"t": 99999999999, "k": "tor')  # a concurrent writer died mid-line
    assert [e["k"] for e in store.session_events("s1")] == ["good"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_store_directory_from_an_older_version_is_tightened():
    d = store.store_dir()
    (d / "sessions").mkdir(exist_ok=True)
    os.chmod(d, 0o755)
    os.chmod(d / "sessions", 0o755)
    store.save("x", source="test", strategy="text")
    store.record("s1", {"k": "x"})
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    assert stat.S_IMODE((d / "sessions").stat().st_mode) == 0o700
