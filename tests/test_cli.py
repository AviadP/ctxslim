import json
import re

import pytest

from ctxslim import cli, store
from ctxslim.compress import compress, render
from ctxslim.hook import process


def _stored(text):
    return store.save(text, source="test", strategy="text")


def test_get_is_byte_identical(capsysbinary):
    text = "a\r\nb\rc\n\x1b[31mred\x1b[0m üñï\n"
    assert cli.main(["get", _stored(text)]) == 0
    assert capsysbinary.readouterr().out == text.encode("utf-8")


def test_lines_and_grep_use_the_numbering_digests_print(capsys, noisy_log):
    comp = compress(noisy_log)
    sid = _stored(noisy_log)
    out = render(comp, sid)
    first, last = map(int, re.search(r"\[… lines (\d+)–(\d+) omitted", out).groups())
    assert cli.main(["lines", sid, f"{first}-{first + 1}"]) == 0
    printed = capsys.readouterr().out.splitlines()
    source = noisy_log.split("\n")
    assert printed == [f"{first}: {source[first - 1]}", f"{first + 1}: {source[first]}"]

    assert cli.main(["grep", sid, "ERROR connection reset"]) == 0
    hit = capsys.readouterr().out.splitlines()[0]
    no = int(hit.split(":")[0])
    assert source[no - 1].endswith("ERROR connection reset by peer (attempt 3/3)")


def test_lines_show_redrawn_progress_as_a_terminal_would(capsys):
    sid = _stored("start\n10%\r50%\r100%\nend\n")
    cli.main(["lines", sid, "1-3"])
    assert capsys.readouterr().out.splitlines() == ["1: start", "2: 100%", "3: end"]


def test_bad_ids_and_ranges_fail_cleanly(capsys):
    assert cli.main(["get", "nope"]) == 1
    assert cli.main(["lines", _stored("x\ny\n"), "5-2"]) == 1
    assert cli.main(["grep", _stored("x\ny\n"), "("]) == 1
    assert "slim:" in capsys.readouterr().err


def test_stats_summarises_hook_activity(capsys, noisy_log):
    payload = {"session_id": "s", "tool_name": "Bash", "tool_input": {"command": "x"},
               "tool_response": {"stdout": noisy_log, "stderr": ""}}
    process(payload)
    process(payload)
    assert cli.main(["stats"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"^log\s+1\s", out, re.M) and re.search(r"^dup\s+1\s", out, re.M)
    assert "TOTAL" in out and "tokens kept out of context" in out


def test_hooks_prints_a_mergeable_snippet(capsys):
    assert cli.main(["hooks"]) == 0
    snippet = json.loads(capsys.readouterr().out)
    assert set(snippet["hooks"]) == {"PostToolUse", "SessionStart", "PostCompact"}
    commands = {h["command"] for groups in snippet["hooks"].values() for g in groups for h in g["hooks"]}
    assert len(commands) == 1 and next(iter(commands)).endswith("hook")


def test_doctor_passes_on_a_working_install(capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"hooks": {"PostToolUse": [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 -m ctxslim hook"}]}]}}))
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "[ok] hook rewrites a large output" in out
    assert "[ok] original retrievable, byte-identical" in out
    assert "[ok] repeat becomes a reference" in out
    assert "[ok] PostToolUse hook registered" in out
    assert "[--] PostCompact hook registered" in out


def test_doctor_flags_a_missing_hook_registration(capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    assert cli.main(["doctor"]) == 1
    assert "[FAIL] PostToolUse hook registered" in capsys.readouterr().out
