import json
import os
import subprocess
import sys
from pathlib import Path

from ctxslim import store
from ctxslim.hook import process

SRC = Path(__file__).resolve().parent.parent / "src"


def _bash_payload(
    stdout: str,
    command: str = "cat big.log",
    session: str = "",
    stderr: str = "",
) -> dict:
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "tool_response": {"stdout": stdout, "stderr": stderr},
    }
    if session:
        payload["session_id"] = session
    return payload


def test_bash_stdout_compressed(noisy_log):
    result = process(_bash_payload(noisy_log))
    assert result is not None
    out = result["hookSpecificOutput"]
    assert out["hookEventName"] == "PostToolUse"
    updated = out["updatedToolOutput"]
    assert isinstance(updated, dict)  # shape mirrors the original response
    assert updated["stderr"] == ""
    assert "slim get " in updated["stdout"]
    assert len(updated["stdout"]) < len(noisy_log) * 0.5


def test_original_retrievable_after_hook(noisy_log):
    result = process(_bash_payload(noisy_log))
    sid = result["hookSpecificOutput"]["updatedToolOutput"]["stdout"].split(
        "slim get "
    )[1][:8]
    assert store.load(sid) == noisy_log


def test_small_output_untouched():
    assert process(_bash_payload("all good\n")) is None


def test_slim_commands_never_recompressed(noisy_log):
    for cmd in ("slim get abcd1234", "slim grep abcd1234 error", "python3 -m ctxslim get abcd1234"):
        assert process(_bash_payload(noisy_log, command=cmd)) is None


def test_string_response(generic_dump):
    payload = {"tool_name": "WebFetch", "tool_input": {}, "tool_response": generic_dump}
    result = process(payload)
    updated = result["hookSpecificOutput"]["updatedToolOutput"]
    assert isinstance(updated, str)
    assert "slim get " in updated


def test_mcp_content_blocks(big_json):
    payload = {
        "tool_name": "mcp__db__query",
        "tool_input": {"sql": "select *"},
        "tool_response": [{"type": "text", "text": big_json}],
    }
    result = process(payload)
    blocks = result["hookSpecificOutput"]["updatedToolOutput"]
    assert isinstance(blocks, list) and blocks[0]["type"] == "text"
    assert "slim get " in blocks[0]["text"]


def test_agent_type_tagged_in_store_source(noisy_log):
    payload = _bash_payload(noisy_log)
    payload["agent_type"] = "Explore"
    assert process(payload) is not None
    (entry,) = store.list_entries()
    assert entry["source"].startswith("[Explore] Bash: cat big.log")


def test_stderr_also_compressed(noisy_log):
    result = process(_bash_payload("ok\n", stderr=noisy_log))
    updated = result["hookSpecificOutput"]["updatedToolOutput"]
    assert updated["stdout"] == "ok\n"
    assert "slim get " in updated["stderr"]


def test_identical_rerun_becomes_reference(noisy_log):
    first = process(_bash_payload(noisy_log, session="sess-1"))
    assert "slim get " in first["hookSpecificOutput"]["updatedToolOutput"]["stdout"]
    second = process(_bash_payload(noisy_log, session="sess-1"))
    ref = second["hookSpecificOutput"]["updatedToolOutput"]["stdout"]
    assert "identical" in ref
    assert "slim get " in ref
    assert len(ref) < 200
    # the referenced id resolves to the full original
    sid = ref.split("slim get ")[1][:8]
    assert store.load(sid) == noisy_log


def test_identical_output_other_session_not_referenced(noisy_log):
    process(_bash_payload(noisy_log, session="sess-1"))
    other = process(_bash_payload(noisy_log, session="sess-2"))
    out = other["hookSpecificOutput"]["updatedToolOutput"]["stdout"]
    # a different session never saw this content: full digest, not a ref
    assert "identical" not in out


def test_near_duplicate_rerun_becomes_diff():
    base = "\n".join(f"[gc] pause {i}ms heap 100MB survivors 3" for i in range(200))
    changed = base.replace("pause 150ms", "pause 9999ms") + "\nOutOfMemoryError: heap"
    r1 = process(_bash_payload(base, command="java -verbose:gc", session="s"))
    assert r1 is not None
    r2 = process(_bash_payload(changed, command="java -verbose:gc", session="s"))
    out = r2["hookSpecificOutput"]["updatedToolOutput"]["stdout"]
    assert "changes vs previous" in out
    assert "+OutOfMemoryError: heap" in out
    assert "slim get " in out
    # the full new output is still retrievable
    sid = out.split("slim get ")[2][:8] if out.count("slim get ") > 1 else None
    assert sid and store.load(sid) == changed


def test_diff_base_requires_same_invocation(noisy_log, generic_dump):
    process(_bash_payload(noisy_log, command="cmd-a", session="s"))
    r = process(_bash_payload(generic_dump, command="cmd-b", session="s"))
    out = r["hookSpecificOutput"]["updatedToolOutput"]["stdout"]
    assert "changes vs previous" not in out


def test_passthrough_still_stored_as_diff_base():
    # An output too small/incompressible to digest is silently stored, so a
    # later rerun of the same command can be replaced by a small diff.
    lines = [f"check {i}: service healthy, latency nominal, queue empty" for i in range(40)]
    v1 = "\n".join(lines)
    v2 = "\n".join(lines[:39] + ["check 39: service DEGRADED, failing over"])
    assert process(_bash_payload(v1, command="status", session="s")) is None
    r2 = process(_bash_payload(v2, command="status", session="s"))
    assert r2 is not None
    out = r2["hookSpecificOutput"]["updatedToolOutput"]["stdout"]
    assert "changes vs previous" in out
    assert "DEGRADED" in out


def test_unknown_shapes_ignored():
    assert process({"tool_name": "X", "tool_response": 42}) is None
    assert process({"tool_name": "X", "tool_response": {"weird": True}}) is None
    assert process({}) is None


def test_fail_open_on_garbage_stdin(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(SRC), "CTXSLIM_STORE": str(tmp_path / "s")}
    proc = subprocess.run(
        [sys.executable, "-m", "ctxslim", "hook"],
        input="this is not json {{{",
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0
    assert proc.stdout == ""


def test_hook_output_is_valid_json(noisy_log, tmp_path):
    env = {**os.environ, "PYTHONPATH": str(SRC), "CTXSLIM_STORE": str(tmp_path / "s")}
    proc = subprocess.run(
        [sys.executable, "-m", "ctxslim", "hook"],
        input=json.dumps(_bash_payload(noisy_log)),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0
    parsed = json.loads(proc.stdout)
    assert "updatedToolOutput" in parsed["hookSpecificOutput"]
