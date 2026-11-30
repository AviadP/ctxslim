import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ctxslim import dedup, store
from ctxslim.hook import process
from ctxslim.rewrite import _is_slim_invocation

SRC = Path(__file__).resolve().parent.parent / "src"


def _bash_payload(stdout, command="cat big.log", session="", stderr="", **extra):
    payload = {
        "hook_event_name": "PostToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "tool_response": {"stdout": stdout, "stderr": stderr, "interrupted": False, "isImage": False},
        **extra,
    }
    if session:
        payload["session_id"] = session
    return payload


def _out(result, key="stdout"):
    return result["hookSpecificOutput"]["updatedToolOutput"][key]


def _id_after(text, marker):
    return text.split(marker)[1].split()[0].rstrip("]);,")


def _varied_log(seed):
    """A log too irregular to shrink much, different on every run only where stated."""
    lines = [f"2026-08-19 10:00:{i % 60:02d} INFO worker {i} finished batch {i * 7}" for i in range(300)]
    lines[seed % 300] = f"2026-08-19 10:09:59 ERROR run {seed} failed with code {seed}"
    return "\n".join(lines)


# --- basic rewriting ------------------------------------------------------------

def test_bash_stdout_compressed_and_shape_preserved(noisy_log):
    result = process(_bash_payload(noisy_log))
    assert result["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    updated = result["hookSpecificOutput"]["updatedToolOutput"]
    # built-in tools ignore a rewrite that does not match their output shape
    assert set(updated) == {"stdout", "stderr", "interrupted", "isImage"}
    assert updated["stderr"] == "" and updated["interrupted"] is False
    assert updated["stdout"].startswith("[ctxslim digest ")
    assert len(updated["stdout"]) < len(noisy_log) * 0.5


def test_original_retrievable_after_hook(noisy_log):
    out = _out(process(_bash_payload(noisy_log)))
    assert store.load(_id_after(out, " get ")) == noisy_log


def test_small_output_untouched():
    assert process(_bash_payload("all good\n")) is None


def test_string_response(generic_dump):
    payload = {"tool_name": "WebFetch", "tool_input": {}, "tool_response": generic_dump}
    updated = process(payload)["hookSpecificOutput"]["updatedToolOutput"]
    assert isinstance(updated, str) and " get " in updated


def test_mcp_content_blocks(big_json):
    payload = {
        "tool_name": "mcp__db__query",
        "tool_input": {"sql": "select *"},
        "tool_response": [{"type": "text", "text": big_json}],
    }
    blocks = process(payload)["hookSpecificOutput"]["updatedToolOutput"]
    assert isinstance(blocks, list) and blocks[0]["type"] == "text"
    assert " get " in blocks[0]["text"]


def test_dict_with_content_blocks(big_json):
    payload = {
        "tool_name": "mcp__db__query",
        "tool_input": {"sql": "select *"},
        "tool_response": {"content": [{"type": "text", "text": big_json}], "isError": False},
    }
    updated = process(payload)["hookSpecificOutput"]["updatedToolOutput"]
    assert updated["isError"] is False
    assert " get " in updated["content"][0]["text"]


def test_stderr_also_compressed(noisy_log):
    updated = process(_bash_payload("ok\n", stderr=noisy_log))["hookSpecificOutput"]["updatedToolOutput"]
    assert updated["stdout"] == "ok\n"
    assert " get " in updated["stderr"]


def test_unknown_shapes_and_images_ignored(noisy_log):
    assert process({"tool_name": "X", "tool_response": 42}) is None
    assert process({"tool_name": "X", "tool_response": {"weird": True}}) is None
    assert process({}) is None
    assert process("not a dict") is None
    image = _bash_payload(noisy_log)
    image["tool_response"]["isImage"] = True
    assert process(image) is None


def test_agent_type_tagged_in_store_source(noisy_log):
    assert process(_bash_payload(noisy_log, agent_type="Explore")) is not None
    (entry,) = store.list_entries()
    assert entry["source"].startswith("[Explore] Bash: cat big.log")


def test_file_command_hint_reaches_the_strategy():
    module = "\n".join(
        f"def handler_{i}(payload):\n    if not payload:\n        raise ValueError('error {i}')\n    return {i}\n"
        for i in range(150)
    )
    out = _out(process(_bash_payload("import os\nimport sys\n\n" + module, command="cat src/app.py")))
    assert "definitions/sections inside" in out


# --- retrieval must never be re-compressed -----------------------------------------

@pytest.mark.parametrize("cmd", [
    "slim get abcd1234",
    "slim grep abcd1234 error",
    "slim lines abcd1234 1-50",
    "/home/u/ctxslim/.venv/bin/slim get abcd1234",
    "~/.local/bin/slim grep abcd1234 'a|b'",
    "cd /tmp && slim get abcd1234 | head -100",
    "python3 -m ctxslim get abcd1234",
    "/usr/bin/python3 -m ctxslim lines abcd1234 1-9",
    "uv run slim get abcd1234",
])
def test_slim_retrieval_is_never_recompressed(cmd, noisy_log):
    assert process(_bash_payload(noisy_log, command=cmd)) is None


@pytest.mark.parametrize("cmd", ["echo make it slim please", "docker build -t slim .", "cat slim.log"])
def test_unrelated_commands_mentioning_slim_are_still_compressed(cmd):
    assert not _is_slim_invocation({"tool_input": {"command": cmd}})


# --- repeats: references ------------------------------------------------------------

def test_identical_rerun_becomes_reference(noisy_log):
    first = _out(process(_bash_payload(noisy_log, session="s1")))
    second = _out(process(_bash_payload(noisy_log, session="s1")))
    assert "identical to an earlier result of `Bash: cat big.log`" in second
    assert len(second) < 250
    assert store.load(_id_after(second, " get ")) == noisy_log
    assert _id_after(second, " get ") == _id_after(first, " get ")  # same content, same id


def test_identical_output_in_another_session_is_not_referenced(noisy_log):
    process(_bash_payload(noisy_log, session="s1"))
    other = _out(process(_bash_payload(noisy_log, session="s2")))
    assert "identical" not in other


def test_subagent_is_not_referred_to_what_only_its_parent_saw(noisy_log):
    process(_bash_payload(noisy_log, session="s1"))  # main conversation
    sub = _out(process(_bash_payload(noisy_log, session="s1", agent_id="agent-7", agent_type="Explore")))
    assert "identical" not in sub  # the subagent has its own context window
    again = _out(process(_bash_payload(noisy_log, session="s1", agent_id="agent-7", agent_type="Explore")))
    assert "identical" in again  # but it can be referred to what it saw itself
    sibling = _out(process(_bash_payload(noisy_log, session="s1", agent_id="agent-8", agent_type="Explore")))
    assert "identical" not in sibling


@pytest.mark.parametrize("event", [
    {"hook_event_name": "PostCompact", "trigger": "auto", "compact_summary": "…"},
    {"hook_event_name": "PreCompact", "trigger": "manual"},
    {"hook_event_name": "SessionStart", "source": "compact"},
    {"hook_event_name": "SessionStart", "source": "clear"},
])
def test_context_reset_invalidates_references(event, noisy_log):
    process(_bash_payload(noisy_log, session="s1"))
    assert process({"session_id": "s1", **event}) is None  # lifecycle events print nothing
    after = _out(process(_bash_payload(noisy_log, session="s1")))
    assert "identical" not in after  # the earlier digest is no longer in context
    assert after.startswith("[ctxslim digest ")
    assert "identical" in _out(process(_bash_payload(noisy_log, session="s1")))


@pytest.mark.parametrize("source", ["startup", "resume"])
def test_session_start_without_reset_keeps_references(source, noisy_log):
    assert process({"session_id": "s1", "hook_event_name": "SessionStart", "source": source}) is None
    process(_bash_payload(noisy_log, session="s1"))
    process({"session_id": "s1", "hook_event_name": "SessionStart", "source": source})
    assert "identical" in _out(process(_bash_payload(noisy_log, session="s1")))


def test_without_lifecycle_hooks_only_recent_output_is_referenced(noisy_log, monkeypatch):
    process(_bash_payload(noisy_log, session="s1"))
    monkeypatch.setenv("CTXSLIM_REF_WINDOW", "0")  # everything is "too old"
    assert "identical" not in _out(process(_bash_payload(noisy_log, session="s1")))
    # once the session reports lifecycle events, the epoch is exact and age stops mattering
    process({"session_id": "s1", "hook_event_name": "SessionStart", "source": "resume"})
    assert "identical" in _out(process(_bash_payload(noisy_log, session="s1")))


# --- repeats: diffs -----------------------------------------------------------------

def test_near_duplicate_rerun_becomes_diff():
    base = "\n".join(f"[gc] pause {i}ms heap 100MB survivors 3" for i in range(200))
    changed = base.replace("pause 150ms", "pause 9999ms") + "\nOutOfMemoryError: heap"
    assert process(_bash_payload(base, command="java -verbose:gc", session="s")) is not None
    out = _out(process(_bash_payload(changed, command="java -verbose:gc", session="s")))
    assert "changes vs its previous output" in out
    assert "+OutOfMemoryError: heap" in out and "+[gc] pause 9999ms" in out
    assert store.load(_id_after(out, "chars): slim get ")) == changed  # full new output retrievable
    assert store.load(_id_after(out, "previous output (slim get ")) == base


def test_diff_base_requires_same_invocation():
    process(_bash_payload(_varied_log(1), command="cmd-a", session="s"))
    out = _out(process(_bash_payload(_varied_log(2), command="cmd-b", session="s")))
    assert "changes vs" not in out  # near-identical text, but a different command


def test_passthrough_still_stored_as_diff_base():
    lines = [f"check {i}: service healthy, latency nominal, queue empty" for i in range(40)]
    v1 = "\n".join(lines)
    v2 = "\n".join(lines[:39] + ["check 39: service DEGRADED, failing over"])
    assert process(_bash_payload(v1, command="status", session="s")) is None
    out = _out(process(_bash_payload(v2, command="status", session="s")))
    assert "changes vs its previous output" in out and "DEGRADED" in out


def test_diff_chain_is_capped():
    """After MAX_CHAIN consecutive diffs the model gets a full digest again, so
    it never has to compose a long chain to know the current state."""
    kinds = []
    for run in range(dedup.MAX_CHAIN + 3):
        result = process(_bash_payload(_varied_log(run), command="make test", session="s"))
        out = _out(result) if result else ""
        kinds.append("diff" if "changes vs its previous output" in out else "full")
    assert kinds[0] == "full"
    assert kinds[1 : dedup.MAX_CHAIN + 1] == ["diff"] * dedup.MAX_CHAIN
    assert kinds[dedup.MAX_CHAIN + 1] == "full"
    assert kinds[dedup.MAX_CHAIN + 2] == "diff"


def test_subagent_does_not_diff_against_parent_output():
    process(_bash_payload(_varied_log(1), command="make test", session="s"))
    result = process(_bash_payload(_varied_log(2), command="make test", session="s", agent_id="a1"))
    assert "changes vs" not in _out(result)


# --- oversized Bash output ------------------------------------------------------------

def test_bash_readback_window_gets_a_short_front_loaded_digest():
    line = "2026-08-19 10:00:00 INFO request completed in 12ms path=/v1/items status=200\n"
    window = (line * 2000)[:30000]  # what the hook sees when the real output is far larger
    out = _out(process(_bash_payload(window, command="kubectl logs api")))
    assert len(out) < 2000  # the harness previews only ~2,000 chars of our rewrite
    first = out.splitlines()[0]
    assert " get " in first  # retrieval info survives even a cut preview
    assert "harness" in first and "30,000" in first
    # the same text from a tool without that ceiling is digested normally
    mcp = process({"tool_name": "mcp__logs__tail", "tool_input": {}, "tool_response": window})
    assert "harness" not in mcp["hookSpecificOutput"]["updatedToolOutput"].splitlines()[0]


# --- fail-open ------------------------------------------------------------------------

def _run_hook(stdin, tmp_path):
    env = {**os.environ, "PYTHONPATH": str(SRC), "CTXSLIM_STORE": str(tmp_path / "s")}
    return subprocess.run(
        [sys.executable, "-m", "ctxslim", "hook"],
        input=stdin, capture_output=True, text=True, env=env, timeout=30,
    )


def test_fail_open_on_garbage_stdin(tmp_path):
    proc = _run_hook("this is not json {{{", tmp_path)
    assert proc.returncode == 0 and proc.stdout == ""


def test_hook_output_is_valid_ascii_json(noisy_log, tmp_path):
    proc = _run_hook(json.dumps(_bash_payload(noisy_log)), tmp_path)
    assert proc.returncode == 0
    assert proc.stdout.isascii()  # safe whatever the locale of the pipe
    parsed = json.loads(proc.stdout)
    assert "…" in parsed["hookSpecificOutput"]["updatedToolOutput"]["stdout"]


def test_lifecycle_events_print_nothing(tmp_path):
    for event in ({"hook_event_name": "SessionStart", "source": "startup"},
                  {"hook_event_name": "PostCompact", "trigger": "auto"},
                  {"hook_event_name": "Stop"}):
        proc = _run_hook(json.dumps({"session_id": "s", **event}), tmp_path)
        assert proc.returncode == 0 and proc.stdout == ""


# --- concurrency ------------------------------------------------------------------------

def test_parallel_hooks_share_a_store_without_corruption(tmp_path):
    """Parallel tool calls run their hooks concurrently, in one session."""
    env = {**os.environ, "PYTHONPATH": str(SRC), "CTXSLIM_STORE": str(tmp_path / "s")}
    env.pop("CTXSLIM_DEBUG", None)
    outputs = [_varied_log(i) for i in range(6)] + [_varied_log(0)] * 6  # distinct + identical
    procs = [
        subprocess.Popen(
            [sys.executable, "-m", "ctxslim", "hook"], env=env, text=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        for _ in outputs
    ]
    for proc, text in zip(procs, outputs):
        # one command per distinct output: identical outputs may race into a
        # reference, but nothing here is a "rerun" of something different
        command = f"job {outputs.index(text)}"
        proc.stdin.write(json.dumps(_bash_payload(text, command=command, session="s")))
        proc.stdin.close()
    results = [(proc.stdout.read(), proc.wait()) for proc in procs]

    os.environ["CTXSLIM_STORE"] = str(tmp_path / "s")
    for (stdout, code), text in zip(results, outputs):
        assert code == 0
        out = json.loads(stdout)["hookSpecificOutput"]["updatedToolOutput"]["stdout"]  # valid JSON
        assert store.load(_id_after(out, " get ")) == text  # nothing torn or mixed up
    events = store.session_events("s")
    assert len(events) == len(outputs)  # every append landed intact
    assert not list((tmp_path / "s").rglob(".tmp-*"))


def test_truncated_window_is_never_called_identical_or_diffed():
    """Two runs can share their first 30k chars and differ beyond what the
    hook is shown; claiming 'unchanged' would be false."""
    line = "2026-08-19 10:00:00 INFO request completed in 12ms path=/v1/items status=200\n"
    window = (line * 2000)[:30000]
    first = _out(process(_bash_payload(window, command="cat app.log", session="s")))
    second = _out(process(_bash_payload(window, command="cat app.log", session="s")))
    assert "identical to an earlier result" not in second and "changes vs" not in second
    assert second == first  # deterministic digest: same bytes, cache-friendly
    # …and a window never serves as the base for a later diff either
    later = window[:25000].replace("status=200", "status=503", 1)
    third = _out(process(_bash_payload(later, command="cat app.log", session="s")))
    assert "changes vs" not in third


@pytest.mark.parametrize("tool", ["Read", "Edit", "Write", "NotebookEdit"])
def test_tools_needing_exact_text_are_never_rewritten(tool, noisy_log):
    payload = {"tool_name": tool, "tool_input": {"file_path": "/x/app.log"},
               "tool_response": {"content": noisy_log, "text": noisy_log}}
    assert process(payload) is None


# --- regressions from the v0.3 code review ---------------------------------------------

def test_unchanged_small_rerun_is_not_reported_as_a_change():
    base = [f"check {i}: service healthy, latency nominal, queue empty" for i in range(40)]
    healthy = "\n".join(base)
    degraded = "\n".join(base[:39] + ["check 39: service DEGRADED, failing over"])
    assert process(_bash_payload(healthy, command="status", session="s")) is None
    assert "DEGRADED" in _out(process(_bash_payload(degraded, command="status", session="s")))
    # third run: identical to the second. Not a change — and not a diff against run 1.
    assert process(_bash_payload(degraded, command="status", session="s")) is None
    # a real change after that is diffed against the latest output
    recovered = _out(process(_bash_payload(healthy, command="status", session="s")))
    assert "-check 39: service DEGRADED" in recovered


def test_rerun_diff_ignores_the_bash_description_field():
    def call(text, description):
        payload = _bash_payload(text, command="make test", session="s")
        payload["tool_input"]["description"] = description
        return process(payload)

    call(_varied_log(1), "Run the tests")
    second = _out(call(_varied_log(2), "Re-run the tests after the fix"))
    assert "changes vs its previous output" in second


@pytest.mark.parametrize("cmd", [
    "'/Users/Jo Smith/ctxslim/.venv/bin/slim' get abcd1234",
    '"/opt/my tools/slim" lines abcd1234 1-9',
    "cd /tmp && '/a b/slim' grep abcd1234 error",
])
def test_retrieval_by_shell_quoted_path_is_never_recompressed(cmd, noisy_log):
    assert process(_bash_payload(noisy_log, command=cmd)) is None


def test_retrieval_command_given_to_the_model_is_always_guarded(monkeypatch, noisy_log):
    """Whatever form slim_command() produces must be recognised by the guard."""
    from ctxslim import rewrite

    monkeypatch.setattr(rewrite.shutil, "which", lambda name: None)
    for argv0, executable in (("/Users/Jo Smith/ctxslim/.venv/bin/slim", "/usr/bin/python3"),
                              ("/x/__main__.py", "/Users/Jo Smith/py/bin/python3")):
        monkeypatch.setattr(rewrite.sys, "argv", [argv0])
        monkeypatch.setattr(rewrite.sys, "executable", executable)
        monkeypatch.setattr(rewrite.os, "access", lambda path, mode: True)
        command = f"{rewrite.slim_command()} get abcd1234"
        assert _is_slim_invocation({"tool_input": {"command": command}}), command


@pytest.mark.parametrize("n,window", [(29_900, False), (30_000, True), (31_234, False), (50_000, True)])
def test_only_output_cut_exactly_at_a_limit_is_treated_as_a_window(n, window):
    line = "2026-08-19 10:00:00 INFO request completed in 12ms path=/v1/items status=200\n"
    text = (line * 3000)[:n]
    first = _out(process(_bash_payload(text, command="cat app.log", session="s"))).splitlines()[0]
    assert ("output limit" in first) is window
    again = _out(process(_bash_payload(text, command="cat app.log", session="s")))
    assert ("identical to an earlier result" in again) is not window  # complete output: deduplicated
