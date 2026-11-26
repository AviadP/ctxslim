import json
import re

import pytest

from ctxslim.compress import MIN_SAVINGS, budget, compress, header, render
from ctxslim.compress.common import split_lines, strip_control


def _json_users(n, **extra):
    return [
        {"id": i, "name": f"user-{i}", "status": "ok" if i % 7 else "stale", **extra}
        for i in range(n)
    ]


# --- gating -------------------------------------------------------------------

def test_below_threshold_passes_through():
    assert compress("short output") is None


def test_threshold_env_override(monkeypatch):
    monkeypatch.setenv("CTXSLIM_THRESHOLD", "100")
    assert compress("x\n" * 2000) is not None


def test_incompressible_prose_passes_through():
    filler = "the quick brown fox jumps over the lazy dog again "
    text = "\n".join(f"note {i}: {filler * 2}" for i in range(25))
    assert 2500 < len(text) < 4000
    assert compress(text) is None


def test_every_digest_respects_the_budget(big_json, noisy_log, generic_dump):
    for text in (big_json, noisy_log, generic_dump):
        comp = compress(text)
        assert comp is not None
        assert len(comp.body) <= budget() * 1.5 + 250


def test_budget_env_shrinks_digests(monkeypatch):
    text = _python_module()
    normal = compress(text)
    monkeypatch.setenv("CTXSLIM_BUDGET", "1200")
    tight = compress(text)
    assert len(tight.body) < len(normal.body) * 0.6
    assert len(tight.body) <= 1200 * 1.5 + 250
    assert "def handler_" in tight.body  # still an outline, just a shorter one


# --- JSON ---------------------------------------------------------------------

def test_small_uniform_json_is_reencoded_losslessly():
    doc = {"env": "prod", "flags": _json_users(70)}
    text = json.dumps(doc, indent=2)
    comp = compress(text)
    assert comp is not None and comp.strategy == "json" and comp.lossless
    assert "(all rows)" in comp.body
    for i in range(70):  # nothing omitted
        assert f"user-{i}\t" in comp.body
    assert "nothing omitted" in header(comp, "abcd1234")


def test_large_uniform_json_becomes_sampled_table_with_profile(big_json):
    comp = compress(big_json)
    assert comp is not None and comp.strategy == "json" and not comp.lossless
    assert len(comp.body) < len(big_json) * (1 - MIN_SAVINGS)
    assert '"total":500' in comp.body
    assert '"<T1: 500 rows>"' in comp.body
    assert "#\tid\tname\tstatus" in comp.body  # keys once, row numbers on the left
    assert "item-0" in comp.body and "item-499" in comp.body
    assert re.search(r"\[… rows \d+–\d+ elided …\]", comp.body)
    # the profile covers the rows the sample cannot show
    assert "all 500 rows" in comp.body
    assert re.search(r"status: ok ×\d+, stale ×\d+", comp.body)
    assert "id 0–499" in comp.body


def test_json_notable_row_is_never_hidden_in_the_elided_middle():
    rows = _json_users(900, phase="Running")
    rows[463]["phase"] = "CrashLoopBackOff"
    rows[463]["name"] = "the-broken-one"
    comp = compress(json.dumps({"items": rows}, indent=1))
    assert comp is not None and not comp.lossless
    assert "463\t463\tthe-broken-one" in comp.body  # shown, with its row number
    assert "CrashLoopBackOff ×1" in comp.body


def test_nested_records_are_flattened_into_a_table():
    pods = [
        {"metadata": {"name": f"pod-{i}", "namespace": "prod"},
         "status": {"phase": "Running", "podIP": f"10.0.0.{i}"},
         "spec": {"containers": [{"name": "app", "image": f"registry/app:{i}", "ports": [80, 443, 8080, 9090]}]}}
        for i in range(60)
    ]
    comp = compress(json.dumps({"items": pods}, indent=2))
    assert comp is not None and comp.strategy == "json"
    assert "metadata.name" in comp.body and "status.podIP" in comp.body
    assert "pod-0" in comp.body and "pod-59" in comp.body
    assert "not tabulated: spec.containers[]" in comp.body
    assert "metadata.namespace=prod" in comp.body  # constants stated once
    assert "{6 keys}" not in comp.body  # never placeholder cells


def test_table_cells_are_unambiguous():
    rows = [{"code": "007", "note": "", "flag": True, "n": 7, "tabbed": "a\tb"} for _ in range(30)]
    rows[0].pop("note")
    for i, r in enumerate(rows):
        r["i"] = i
    comp = compress(json.dumps(rows, indent=4))
    assert comp is not None and comp.lossless
    table = [ln.split("\t") for ln in comp.body.splitlines()]
    cols = next(row for row in table if "code" in row)
    by_i = {row[cols.index("i")]: dict(zip(cols, row)) for row in table if len(row) == len(cols)}
    assert by_i["5"]["code"] == '"007"'  # a string that looks like a number stays a string
    assert by_i["5"]["n"] == "7" and by_i["5"]["flag"] == "true"
    assert by_i["5"]["note"] == '""'  # empty string …
    assert by_i["0"]["note"] == ""  # … is not the same as an absent key
    assert by_i["5"]["tabbed"] == '"a\\tb"'


def test_irregular_json_arrays_are_sampled():
    items = [{"id": i, f"only_{i}": {"a": i, "b": [i] * 9, "c": "x" * 30}} for i in range(80)]
    comp = compress(json.dumps({"items": items}, indent=2))
    assert comp is not None and comp.strategy == "json"
    assert "<T" not in comp.body
    assert re.search(r"… \d+ more items, keys:", comp.body)


def test_json_hex_and_blob_clipping():
    doc = {
        "digest": "sha256:" + "ab12" * 16,
        "image": "registry.local/api@sha256:" + "cd34" * 16,
        "payload": "QUJD" * 2000,
        "note": "hello world",
    }
    comp = compress(json.dumps(doc))
    assert comp is not None
    assert "hex]" in comp.body and "b64ish]" in comp.body
    assert "hello world" in comp.body
    assert "sha256:ab12ab12ab12" in comp.body  # clipped, not removed


def test_ndjson_becomes_a_table_and_surfaces_errors():
    lines = [json.dumps({"ts": f"09:{i // 60:02d}:{i % 60:02d}", "level": "info", "msg": "ok", "ms": i})
             for i in range(400)]
    lines[217] = json.dumps({"ts": "09:03:37", "level": "error", "msg": "pool exhausted", "ms": 0})
    comp = compress("\n".join(lines))
    assert comp is not None and comp.strategy == "jsonl"
    assert comp.body.splitlines()[1].startswith("line\tts\tlevel\tmsg")
    assert "218\t09:03:37\terror\tpool exhausted" in comp.body  # numbered by source line
    assert "level: info ×399, error ×1" in comp.body


# --- diffs --------------------------------------------------------------------

def _diff(nfiles=12, wrong_counts=False):
    out = ["commit 4f2a9c1d7e3b8a6f5c4d3e2f1a0b9c8d7e6f5a4b", "Author: A <a@example.com>", "",
           "    Move retries into the transport", ""]
    for f in range(nfiles):
        out += [f"diff --git a/src/mod_{f}.py b/src/mod_{f}.py", "index 111..222 100644",
                f"--- a/src/mod_{f}.py", f"+++ b/src/mod_{f}.py"]
        body = []
        for i in range(30):
            body.append(f" context line {i} in module {f}")
            if i % 5 == 0:
                body += [f"-old value {i} in {f}", f"+new value {i} in {f}"]
        old = sum(1 for ln in body if ln[0] in " -")
        new = sum(1 for ln in body if ln[0] in " +")
        if wrong_counts:
            old, new = old + 40, new + 40
        out += [f"@@ -10,{old} +10,{new} @@ def handler_{f}():"] + body
    return "\n".join(out)


def test_diff_lists_every_file_and_shows_changed_lines():
    text = _diff()
    comp = compress(text)
    assert comp is not None and comp.strategy == "patch"
    assert "Move retries into the transport" in comp.body
    assert "[diff: 12 files, +72 −72" in comp.body
    lines = split_lines(text)
    for f in range(12):
        row = re.search(rf"src/mod_{f}\.py  \+6 −6  1 hunk  lines (\d+)–(\d+)", comp.body)
        assert row, f"file {f} missing from the table"
        start, end = int(row.group(1)), int(row.group(2))
        assert lines[start - 1].startswith(f"diff --git a/src/mod_{f}.py")  # ranges are real
        assert lines[end - 1].startswith(" context line 29")
    assert "+new value 0 in 0" in comp.body and "-old value 0 in 0" in comp.body
    assert " context line 3 in module 0" not in comp.body  # context is not what changed


def test_diff_with_wrong_hunk_counts_does_not_swallow_files():
    comp = compress(_diff(wrong_counts=True))
    assert comp is not None and comp.strategy == "patch"
    assert "[diff: 12 files" in comp.body


def test_diff_removed_line_starting_with_dashes_is_not_a_file_header():
    out = ["diff --git a/notes.md b/notes.md", "--- a/notes.md", "+++ b/notes.md", "@@ -1,3 +1,2 @@",
           " keep", "--- this removed line starts with dashes", " keep too"]
    out += ["diff --git a/z.py b/z.py", "--- a/z.py", "+++ b/z.py", "@@ -1,60 +1,60 @@"]
    out += [f" line {i} " + "x" * 80 for i in range(60)]
    comp = compress("\n".join(out))
    assert comp is not None and comp.strategy == "patch"
    assert "[diff: 2 files" in comp.body
    assert "--- this removed line starts with dashes" in comp.body


# --- search results, diagnostics, listings --------------------------------------

def test_small_grep_output_is_regrouped_losslessly():
    lines = [f"src/pkg/very/long/path/module_{f}.py:{10 * k}:    return compute_{k}(x)"
             for f in range(8) for k in range(12)]
    comp = compress("\n".join(lines))
    assert comp is not None and comp.strategy == "matches" and comp.lossless
    assert comp.body.count("src/pkg/very/long/path/module_3.py") == 1  # path stated once
    for k in range(12):
        assert f"  {10 * k}:    return compute_{k}(x)" in comp.body


def test_diagnostics_keep_every_file_and_the_rare_error():
    lines = []
    for f in range(40):
        for k in range(12):
            lines.append(f"src/app/view_{f}.tsx({k * 9 + 1},5): error TS2345: Argument of type 'string' is not assignable.")
    lines[311] = "src/app/view_25.tsx(99,1): error TS2307: Cannot find module '@app/legacy-auth'."
    lines += ["", "Found 480 errors in 40 files."]
    comp = compress("\n".join(lines))
    assert comp is not None and comp.strategy == "matches" and not comp.lossless
    for f in range(40):
        assert f"src/app/view_{f}.tsx (12)" in comp.body
    assert "Cannot find module '@app/legacy-auth'" in comp.body  # ×1 among 480
    assert re.search(r"×479\t.*TS2345", comp.body)
    assert "Found 480 errors in 40 files." in comp.body


def test_timestamped_logs_are_not_mistaken_for_grep_output():
    lines = [f"2026/08/19 09:14:{i % 60:02d} worker {i} finished batch" for i in range(300)]
    comp = compress("\n".join(lines))
    assert comp is not None and comp.strategy == "log"


def test_path_listing_is_grouped_by_directory():
    paths = [f"./pkg/dir_{d}/file_{i:03d}.py" for d in range(30) for i in range(40)]
    comp = compress("\n".join(paths))
    assert comp is not None and comp.strategy == "paths"
    assert "1200 paths in 30 directories" in comp.body
    for d in range(30):
        assert f"./pkg/dir_{d}/ (40):" in comp.body
    assert "by extension: .py ×1200" in comp.body


def test_csv_gets_header_rows_and_a_column_profile():
    rows = ["order_id,customer,status,amount"]
    rows += [f"ORD-{i},cust-{i % 50},{'paid' if i % 9 else 'refunded'},{i * 3 % 400}.50" for i in range(600)]
    comp = compress("\n".join(rows))
    assert comp is not None and comp.strategy == "table"
    assert "order_id,customer,status,amount" in comp.body
    assert "ORD-0," in comp.body and "ORD-599," in comp.body
    assert re.search(r"status: paid ×\d+, refunded ×\d+", comp.body)


# --- file contents --------------------------------------------------------------

def _python_module(n_funcs=60):
    out = ['"""Billing helpers."""', "", "import os", "import json", "from typing import Any", "", ""]
    for i in range(n_funcs):
        out += [f"def handler_{i}(payload: dict) -> Any:", f'    """Handle case {i}."""',
                "    if not payload:", f'        raise ValueError("error: empty payload {i}")',
                "    try:", "        return json.dumps(payload)", "    except TypeError:",
                '        log.warning("failed to encode")', "        return None", "", ""]
    return "\n".join(out)


def test_source_code_gets_an_outline_not_error_picking():
    text = _python_module()
    comp = compress(text)
    assert comp is not None and comp.strategy == "code"
    lines = split_lines(text)
    listed = re.findall(r"^  (\d+): +(def handler_\d+)", comp.body, re.M)
    assert len(listed) > 40
    for no, name in listed:
        assert lines[int(no) - 1].startswith(name)  # outline line numbers are exact
    # error-ish words are ordinary code here: no scattered "raise ValueError" lines
    assert comp.body.count("raise ValueError") <= 4


def test_file_command_hint_selects_outline_for_config():
    text = "\n".join(f"service_{i}:\n  image: registry/app:{i}\n  replicas: {i % 4}\n  env:\n    - LOG=1"
                     for i in range(200))
    comp = compress(text, hint="cat deploy/values.yaml")
    assert comp is not None and comp.strategy == "config"
    lines = split_lines(text)
    listed = re.findall(r"^  (\d+): (service_\d+:)$", comp.body, re.M)
    assert len(listed) >= 30
    for no, name in listed:
        assert lines[int(no) - 1] == name
    # too many sections to list all: the sample still spans the whole file
    assert int(listed[-1][0]) > 0.9 * len(lines)


def test_markdown_outline_lists_headings_with_line_numbers():
    out = ["# Runbook", ""]
    for i in range(40):
        out += [f"## Section {i}", ""] + [f"Paragraph text about topic {i} line {k}." for k in range(8)] + [""]
    text = "\n".join(out)
    comp = compress(text)
    assert comp is not None and comp.strategy == "markdown"
    lines = split_lines(text)
    for no, title in re.findall(r"^  (\d+): (## Section \d+)$", comp.body, re.M):
        assert lines[int(no) - 1] == title
    assert "## Section 39" in comp.body


# --- logs and unknown command output ----------------------------------------------

def test_logs_keep_errors_and_summarize_repeats(noisy_log):
    comp = compress(noisy_log)
    assert comp is not None and comp.strategy == "log"
    assert len(comp.body) < len(noisy_log) * 0.2
    assert "ERROR connection reset by peer" in comp.body
    assert "ERROR Traceback" in comp.body
    assert "shutting down" in comp.body  # tail preserved
    assert "omitted" in comp.body
    assert "repeating pattern" in comp.body and "×" in comp.body


def test_log_traceback_context_and_one_off_lines_kept():
    lines = [f"2026-08-19 10:00:{i % 60:02d} INFO tick {i}" for i in range(900)]
    lines[450:451] = [
        "2026-08-19 10:02:30 ERROR Traceback (most recent call last):",
        '  File "/app/main.py", line 5, in run',
        "    do_work()",
        "ValueError: bad state",
    ]
    lines[200] = "2026-08-19 10:03:20 INFO config reloaded from /etc/app.toml"
    comp = compress("\n".join(lines))
    assert comp is not None and comp.strategy == "log"
    assert 'File "/app/main.py"' in comp.body
    assert "ValueError: bad state" in comp.body
    assert "config reloaded from /etc/app.toml" in comp.body  # a one-off among repeats


def test_markers_carry_exact_line_ranges(noisy_log):
    comp = compress(noisy_log)
    lines = split_lines(noisy_log)
    shown = [ln for ln in comp.body.split("\n\n[")[0].splitlines()]
    cursor = 0
    for ln in shown:
        m = re.match(r"\[… lines? (\d+)(?:–(\d+))? omitted", ln)
        if m:
            first, last = int(m.group(1)), int(m.group(2) or m.group(1))
            assert first == cursor + 1
            cursor = last
        else:
            assert ln == lines[cursor]
            cursor += 1
    assert cursor == len(lines)


def test_hidden_error_lines_are_counted_not_silently_dropped():
    import random

    rng = random.Random(7)
    words = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel", "india"]
    lines = [" ".join(rng.choices(words, k=rng.randint(6, 12))) for _ in range(400)]
    for i in range(50, 350):
        lines[i] = f"unexpected failure while handling {' '.join(rng.choices(words, k=4))}"
    comp = compress("\n".join(lines))
    assert comp is not None and comp.strategy == "text"
    assert "unexpected failure while handling" in comp.body
    m = re.search(r"incl\. (\d+) more error/warning lines", comp.body)
    assert m and int(m.group(1)) > 100  # 300 errors cannot all fit: say so


def test_generic_text_head_tail(generic_dump):
    comp = compress(generic_dump)
    assert comp is not None and comp.strategy == "text"
    assert generic_dump.splitlines()[0][:200] in comp.body
    assert generic_dump.splitlines()[-1][:200] in comp.body
    assert "omitted" in comp.body


def test_structureless_blob_tightly_elided():
    import random

    rng = random.Random(1)
    blob = "".join(rng.choice("abcdefghij") for _ in range(60_000))
    comp = compress(blob)
    assert comp is not None and comp.strategy == "blob"
    assert len(comp.body) < 1500
    assert "omitted" in comp.body


# --- terminal noise ---------------------------------------------------------------

def test_ansi_and_progress_redraws_are_removed():
    frames = "\r".join(f"\x1b[32m{'#' * k}\x1b[0m {k * 2}%" for k in range(1, 51))
    text = "\n".join([f"Downloading pkg{i}\n{frames}" for i in range(12)] + ["\x1b[33mDone: 12 packages\x1b[0m"])
    comp = compress(text)
    assert comp is not None and comp.strategy == "clean" and comp.lossless
    assert "\x1b" not in comp.body and "\r" not in comp.body
    assert "Done: 12 packages" in comp.body
    assert comp.body.count("100%") == 12  # each bar collapses to its final state


def test_cleanup_never_changes_line_numbering():
    text = "a\r\nb\x1b[1mold\x1b[0m\rdone!\nc\n"
    assert len(split_lines(strip_control(text))) == len(split_lines(text)) == 3
    # the redraw overwrites what was there, as a terminal would show it
    assert split_lines(strip_control(text)) == ["a", "done!", "c"]


# --- header -----------------------------------------------------------------------

def test_header_comes_first_and_names_the_retrieval_commands(big_json):
    comp = compress(big_json)
    out = render(comp, "abcd1234")
    first = out.splitlines()[0]
    assert first.startswith("[ctxslim digest ")
    for cmd in ("slim get abcd1234", "slim grep abcd1234", "slim lines abcd1234"):
        assert cmd in first
    alt = render(comp, "abcd1234", slim="/opt/venv/bin/slim", note="NOTE: partial")
    assert "/opt/venv/bin/slim get abcd1234" in alt.splitlines()[0]
    assert "NOTE: partial" in alt.splitlines()[0]


@pytest.mark.parametrize("text", ["{not json " + "x" * 6000, "[1, 2, " * 2000])
def test_broken_json_falls_back_without_crashing(text):
    comp = compress(text)
    assert comp is None or comp.strategy in ("blob", "text")


# --- truncated JSON and robustness ---------------------------------------------------

def test_json_cut_off_by_an_output_limit_is_still_digested_as_json():
    doc = json.dumps({"total": 900, "users": _json_users(900)}, indent=2)
    comp = compress(doc[:30000])  # what a 30k read-back of a larger document looks like
    assert comp is not None and comp.strategy == "json" and not comp.lossless
    assert "cut off after" in comp.body.splitlines()[0]
    assert "#\tid\tname\tstatus" in comp.body
    rows = int(re.search(r"T1 users: (\d+) rows", comp.body).group(1))
    assert 300 < rows < 900
    # the record at the cut is dropped whole, not shown with half its keys
    assert f"{rows - 1}\t{rows - 1}\tuser-{rows - 1}\t" in comp.body


def test_strategy_failure_degrades_instead_of_raising(monkeypatch):
    from ctxslim.compress import jsonlike

    def boom(*args, **kwargs):
        raise RuntimeError("strategy bug")

    monkeypatch.setattr(jsonlike, "compress_json", boom)
    text = json.dumps(_json_users(400))
    with pytest.raises(RuntimeError):
        compress(text)  # tests run with CTXSLIM_DEBUG=1
    monkeypatch.delenv("CTXSLIM_DEBUG")
    comp = compress(text)
    assert comp is not None and "omitted" in comp.body


def test_no_input_shape_crashes_or_blows_the_budget():
    import random

    rng = random.Random(42)
    alphabet = "abcdefghijklmnopqrstuvwxyz0123456789 \t,:;/\\-_=+()[]{}<>\"'|#@!?.\n\r\x1b"
    samples = [
        "\n" * 9000,
        " \n\t\n" * 3000,
        "x" * 50_000,
        "é✓漢字 " * 4000,
        "[" * 3000 + "]" * 3000,
        "[" * 40_000,
        "{}" + " " * 8000,
        "[]\n" * 3000,
        '{"a": 1}\n' * 2000,
        "a,b,c\n" + ",,\n" * 3000,
        ",,,\n" * 3000,
        "@@ -1,2 +1,2 @@\n" * 500,
        "diff --git a/x b/x\n" * 500,
        "--- a\n+++ b\n@@ -1 +1 @@\n-x\n+y\n" * 300,
        ":1:\n" * 3000,
        "a/b:1:" + "y" * 9000,
        "/\n" * 4000,
        "# \n" * 4000,
        "def f():\n" * 2000,
        "\x1b[31m" * 5000,
        "\r" * 9000,
        "x\r" * 9000,
    ]
    for _ in range(60):
        n = rng.randint(4100, 30000)
        samples.append("".join(rng.choice(alphabet) for _ in range(n)))
    for _ in range(30):  # line-shaped noise
        samples.append("\n".join(
            "".join(rng.choice(alphabet[:60]) for _ in range(rng.randint(0, 120)))
            for _ in range(rng.randint(40, 600))))
    for text in samples:
        comp = compress(text)
        if comp is not None:
            assert len(comp.body) <= len(text)
            if not comp.lossless:
                assert len(comp.body) <= budget() * 1.5 + 250, comp.strategy
            assert render(comp, "abcd1234").count("\n") >= 1
