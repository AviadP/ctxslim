import json

from ctxslim.compress import MIN_SAVINGS, compress, footer


def test_below_threshold_passes_through():
    assert compress("short output") is None


def test_threshold_env_override(monkeypatch):
    monkeypatch.setenv("CTXSLIM_THRESHOLD", "100")
    text = "x\n" * 2000
    assert compress(text) is not None


def test_uniform_json_arrays_become_tables(big_json):
    comp = compress(big_json)
    assert comp is not None and comp.strategy == "json"
    assert len(comp.body) < len(big_json) * (1 - MIN_SAVINGS)
    # skeleton keeps surrounding structure and points at the table
    assert '"total":500' in comp.body
    assert '"<T1: 500 rows>"' in comp.body
    # keys stated once, head and tail rows survive, elision is explicit
    assert "id\tname\tstatus" in comp.body
    assert "item-0" in comp.body
    assert "item-499" in comp.body
    assert "489 rows elided" in comp.body


def test_irregular_json_arrays_are_sampled():
    # Nested per-item structure must NOT be flattened into placeholder cells.
    items = [
        {"id": i, "meta": {"a": i, "b": [i, i + 1], "c": "x" * 30}}
        for i in range(80)
    ]
    comp = compress(json.dumps({"items": items}, indent=2))
    assert comp is not None and comp.strategy == "json"
    assert "<T" not in comp.body  # no table
    assert '"meta":' in comp.body  # real nested values kept in the samples
    assert "73 more items" in comp.body


def test_json_hex_and_blob_clipping():
    doc = {
        "digest": "sha256:" + "ab12" * 16,
        "image": "registry.local/api@sha256:" + "cd34" * 16,
        "payload": "QUJD" * 100,
        "note": "hello world",
    }
    comp = compress(json.dumps(doc) + " " * 5000)  # pad past threshold
    if comp is None:  # padding stripped by json parse? ensure compression ran
        raise AssertionError("expected compression")
    assert "hex]" in comp.body
    assert "b64ish]" in comp.body
    assert "hello world" in comp.body
    # clipped, not removed: a recognizable prefix survives
    assert "sha256:ab12ab12ab12" in comp.body


def test_logs_keep_errors_and_summarize_repeats(noisy_log):
    comp = compress(noisy_log)
    assert comp is not None and comp.strategy == "log"
    assert len(comp.body) < len(noisy_log) * 0.2
    assert "ERROR connection reset by peer" in comp.body
    assert "ERROR Traceback" in comp.body
    assert "shutting down" in comp.body  # tail preserved
    assert "omitted" in comp.body
    # repeating patterns are counted, not silently dropped
    assert "repeating patterns" in comp.body
    assert "×" in comp.body


def test_log_traceback_context_lines_kept():
    lines = [f"2026-08-19 10:00:{i % 60:02d} INFO tick {i}" for i in range(300)]
    lines[150:151] = [
        "2026-08-19 10:02:30 ERROR Traceback (most recent call last):",
        '  File "/app/main.py", line 5, in run',
        "    do_work()",
        "ValueError: bad state",
    ]
    comp = compress("\n".join(lines) * 3)
    assert comp is not None
    assert 'File "/app/main.py"' in comp.body
    assert "ValueError: bad state" in comp.body


def test_generic_text_head_tail(generic_dump):
    comp = compress(generic_dump)
    assert comp is not None and comp.strategy == "text"
    first_line = generic_dump.splitlines()[0]
    last_line = generic_dump.splitlines()[-1]
    assert first_line in comp.body
    assert last_line in comp.body
    assert "omitted" in comp.body


def test_structureless_blob_tightly_elided():
    import random

    rng = random.Random(1)
    blob = "".join(rng.choice("abcdefghij") for _ in range(60_000))
    comp = compress(blob)
    assert comp is not None and comp.strategy == "text"
    assert len(comp.body) < 1500
    assert "omitted" in comp.body


def test_incompressible_prose_passes_through():
    # Just over threshold, prose-like (too few lines to read as a log):
    # head+tail elision would not save enough, so it must pass through
    # rather than grow or barely shrink.
    filler = "the quick brown fox jumps over the lazy dog again "
    text = "\n".join(f"note {i}: {filler * 2}" for i in range(45))
    assert 4000 < len(text) < 5200
    assert compress(text) is None


def test_footer_format(big_json):
    comp = compress(big_json)
    f = footer(comp, "abcd1234")
    assert "slim get abcd1234" in f
    assert "slim grep abcd1234" in f
    assert "slim lines abcd1234" in f
    assert "chars" in f
