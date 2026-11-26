"""slim — CLI entry point.

Pipe mode:   <command> | slim
Retrieval:   slim get <id> | slim grep <id> <pattern> | slim lines <id> A-B
Maintenance: slim ls | slim clean | slim stats
Setup:       slim hooks (print the settings.json snippet) | slim doctor (self-check)
Hook:        slim hook   (Claude Code hook adapter; reads JSON on stdin)
"""

import sys

MAX_GREP_MATCHES = 500


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["hook"]:
        # Hot path: runs after every tool call, so skip argparse entirely.
        from . import hook

        return hook.main()

    import argparse

    from . import store

    parser = argparse.ArgumentParser(
        prog="slim", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd")
    p_get = sub.add_parser("get", help="print the full stored original, byte-identical")
    p_get.add_argument("id")
    p_grep = sub.add_parser("grep", help="search a stored original (regex)")
    p_grep.add_argument("id")
    p_grep.add_argument("pattern")
    p_lines = sub.add_parser("lines", help="print a 1-based inclusive line range, e.g. 100-200")
    p_lines.add_argument("id")
    p_lines.add_argument("range")
    sub.add_parser("ls", help="list stored originals")
    sub.add_parser("clean", help="purge entries older than the TTL")
    sub.add_parser("stats", help="what ctxslim saved, from the local session logs")
    sub.add_parser("hooks", help="print the Claude Code settings.json hooks snippet")
    sub.add_parser("doctor", help="check the installation end to end")
    sub.add_parser("hook", help="Claude Code hook adapter (reads JSON on stdin)")
    args = parser.parse_args(argv)

    if args.cmd not in ("clean", "doctor", "hooks"):
        store.clean()  # opportunistic TTL purge

    try:
        if args.cmd is None:
            return _pipe()
        if args.cmd == "get":
            sys.stdout.buffer.write(store.load(args.id).encode("utf-8", "surrogatepass"))
            sys.stdout.buffer.flush()
            return 0
        if args.cmd == "grep":
            return _grep(args.id, args.pattern)
        if args.cmd == "lines":
            return _lines(args.id, args.range)
        if args.cmd == "ls":
            return _ls()
        if args.cmd == "clean":
            print(f"removed {store.clean()} expired file(s)")
            return 0
        if args.cmd == "stats":
            return _stats()
        if args.cmd == "hooks":
            return _hooks()
        if args.cmd == "doctor":
            return _doctor()
    except (ValueError, FileNotFoundError) as exc:
        print(f"slim: {exc}", file=sys.stderr)
        return 1
    return 0


def _stored_lines(sid: str) -> list[str]:
    """Lines as digests number them: split on "\\n", control noise removed."""
    from . import store
    from .compress.common import split_lines, strip_control

    return split_lines(strip_control(store.load(sid)))


def _pipe() -> int:
    from . import store
    from .compress import compress, render
    from .rewrite import slim_command

    if sys.stdin.isatty():
        print("slim: pipe input expected, e.g.  <command> | slim", file=sys.stderr)
        return 1
    text = sys.stdin.read()
    comp = compress(text)
    if comp is None:
        sys.stdout.write(text)
        return 0
    sid = store.save(text, source="pipe", strategy=comp.strategy)
    sys.stdout.write(render(comp, sid, slim_command()) + "\n")
    return 0


def _grep(sid: str, pattern: str) -> int:
    import re

    try:
        rx = re.compile(pattern)
    except re.error as exc:
        print(f"slim: bad regex: {exc}", file=sys.stderr)
        return 1
    matches = 0
    for n, line in enumerate(_stored_lines(sid), start=1):
        if rx.search(line):
            matches += 1
            if matches > MAX_GREP_MATCHES:
                print(f"[… more matches truncated at {MAX_GREP_MATCHES} …]")
                break
            print(f"{n}: {line}")
    if matches == 0:
        print("(no matches)")
    return 0


def _lines(sid: str, spec: str) -> int:
    import re

    m = re.match(r"^(\d+)[-:–](\d+)$", spec)
    if not m:
        print(f"slim: bad range '{spec}' (expected A-B, e.g. 100-200)", file=sys.stderr)
        return 1
    start, end = int(m.group(1)), int(m.group(2))
    if start < 1 or end < start:
        print(f"slim: bad range '{spec}'", file=sys.stderr)
        return 1
    all_lines = _stored_lines(sid)
    for n in range(start, min(end, len(all_lines)) + 1):
        print(f"{n}: {all_lines[n - 1]}")
    return 0


def _ls() -> int:
    import time

    from . import store

    entries = store.list_entries()
    if not entries:
        print("(store is empty)")
        return 0
    now = time.time()
    print(f"{'ID':<14}{'AGE':<8}{'CHARS':>10}  {'TYPE':<9}SOURCE")
    for e in entries:
        age = _human_age(now - e.get("ts", now))
        print(
            f"{e.get('id', '?'):<14}{age:<8}{e.get('chars', 0):>10,}  "
            f"{e.get('strategy', '?'):<9}{e.get('source', '?')}"
        )
    return 0


def _stats() -> int:
    from collections import defaultdict

    from . import store

    events = store.all_events()
    if not events:
        print("(no hook activity recorded yet)")
        return 0
    by = defaultdict(lambda: [0, 0, 0])
    for e in events:
        row = by[e.get("rep", "?")]
        row[0] += 1
        row[1] += int(e.get("o", 0))
        row[2] += int(e.get("c", 0))
    print(f"{'TYPE':<10}{'CALLS':>7}{'ORIGINAL':>13}{'IN CONTEXT':>13}{'SAVED':>8}")
    tot = [0, 0, 0]
    for rep, (calls, orig, shown) in sorted(by.items(), key=lambda kv: kv[1][2] - kv[1][1]):
        saved = f"{100 * (1 - shown / orig):.0f}%" if orig else "—"
        print(f"{rep:<10}{calls:>7,}{orig:>13,}{shown:>13,}{saved:>8}")
        tot = [tot[0] + calls, tot[1] + orig, tot[2] + shown]
    saved = f"{100 * (1 - tot[2] / tot[1]):.0f}%" if tot[1] else "—"
    print(f"{'TOTAL':<10}{tot[0]:>7,}{tot[1]:>13,}{tot[2]:>13,}{saved:>8}")
    print(
        f"\nchars, over the last {store.ttl_seconds() // 3600}h, for outputs of 1,500+ chars; "
        f"roughly {(tot[1] - tot[2]) // 4:,} tokens kept out of context.\n"
        "'raw' = passed through untouched; 'dup'/'rerun' = repeat reference / diff."
    )
    return 0


def _hook_command() -> str:
    import os
    import shlex

    exe = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else ""
    if os.path.basename(exe).startswith("slim") and os.access(exe, os.X_OK):
        return f"{shlex.quote(exe)} hook"
    return f"{shlex.quote(sys.executable)} -m ctxslim hook"


def _hooks() -> int:
    import json

    cmd = {"type": "command", "command": _hook_command(), "timeout": 10}
    snippet = {
        "hooks": {
            "PostToolUse": [
                {"matcher": "Bash", "hooks": [cmd]},
                {"matcher": "mcp__.*", "hooks": [cmd]},
            ],
            "SessionStart": [{"hooks": [cmd]}],
            "PostCompact": [{"hooks": [cmd]}],
        }
    }
    print(json.dumps(snippet, indent=2))
    print(
        "\n# Merge into ~/.claude/settings.json (or a project's .claude/settings.json),\n"
        "# then restart Claude Code. SessionStart/PostCompact are optional: they let\n"
        "# repeat references track context resets exactly.",
        file=sys.stderr,
    )
    return 0


def _registered_events() -> tuple[dict, list[str]]:
    """Which hook events reference `slim hook` in the usual settings files."""
    import json
    import shlex
    import shutil
    from pathlib import Path

    events = {"PostToolUse": False, "SessionStart": False, "PostCompact": False}
    missing = []
    for path in (
        Path.home() / ".claude" / "settings.json",
        Path.cwd() / ".claude" / "settings.json",
        Path.cwd() / ".claude" / "settings.local.json",
    ):
        try:
            hooks = json.loads(path.read_text()).get("hooks", {})
        except (OSError, ValueError, AttributeError):
            continue
        for event in events:
            for group in hooks.get(event) or []:
                for h in group.get("hooks", []) if isinstance(group, dict) else []:
                    command = str(h.get("command", "")) if isinstance(h, dict) else ""
                    if "slim" not in command or "hook" not in command:
                        continue
                    events[event] = True
                    try:
                        exe = shlex.split(command)[0]
                    except (ValueError, IndexError):
                        continue
                    if not shutil.which(exe):
                        missing.append(f"{exe} (in {path})")
    return events, missing


def _doctor() -> int:
    import os
    import tempfile

    from . import __version__, store
    from .hook import process
    from .rewrite import slim_command

    ok = True

    def check(label: str, good: bool, detail: str = "") -> None:
        nonlocal ok
        ok = ok and good
        print(f"[{'ok' if good else 'FAIL'}] {label}" + (f" — {detail}" if detail else ""))

    print(f"ctxslim {__version__}")
    d = store.store_dir()
    check("store writable", os.access(d, os.W_OK), str(d))

    # End to end: a payload through the real hook pipeline, in a throwaway store.
    saved = os.environ.get("CTXSLIM_STORE")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["CTXSLIM_STORE"] = tmp
        try:
            text = "\n".join(f"2026-01-01 00:00:{i % 60:02d} INFO tick {i}" for i in range(600))
            payload = {
                "session_id": "doctor", "hook_event_name": "PostToolUse", "tool_name": "Bash",
                "tool_input": {"command": "doctor"},
                "tool_response": {"stdout": text, "stderr": "", "interrupted": False, "isImage": False},
            }
            result = process(payload)
            out = result["hookSpecificOutput"]["updatedToolOutput"]["stdout"] if result else ""
            check("hook rewrites a large output", bool(out) and len(out) < len(text) / 2,
                  f"{len(text):,} → {len(out):,} chars")
            sid = out.split(" get ")[1].split()[0] if " get " in out else ""
            check("original retrievable, byte-identical", bool(sid) and store.load(sid) == text)
            again = process(payload)
            ref = again["hookSpecificOutput"]["updatedToolOutput"]["stdout"] if again else ""
            check("repeat becomes a reference", "identical" in ref)
        except Exception as exc:  # noqa: BLE001 - doctor reports, it never raises
            check("hook pipeline", False, repr(exc))
        finally:
            if saved is None:
                os.environ.pop("CTXSLIM_STORE", None)
            else:
                os.environ["CTXSLIM_STORE"] = saved

    cmd = slim_command()
    check("retrieval command given to the model", True, cmd)
    if cmd != "slim":
        print("       `slim` is not on PATH as this tool, so digests use the absolute form above;\n"
              "       `uv tool install --editable <repo>` or a symlink into ~/.local/bin shortens it")

    events, missing = _registered_events()
    for exe in missing:
        check("hook command exists", False, exe)
    check("PostToolUse hook registered", events["PostToolUse"],
          "" if events["PostToolUse"] else "run `slim hooks` and merge the snippet into settings.json")
    for event in ("SessionStart", "PostCompact"):
        state = "ok" if events[event] else "--"
        hint = "" if events[event] else " — optional: keeps repeat references exact across compaction"
        print(f"[{state}] {event} hook registered{hint}")
    return 0 if ok else 1


def _human_age(seconds: float) -> str:
    if seconds < 60:
        return f"{int(seconds)}s"
    if seconds < 3600:
        return f"{int(seconds / 60)}m"
    return f"{seconds / 3600:.1f}h"
