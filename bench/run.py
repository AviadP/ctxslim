"""Benchmark: estimated tokens ctxslim injects into Claude's context.

Feeds the corpus through the real PostToolUse hook (`ctxslim.hook.process`)
against an isolated store, and measures what actually lands in context: the
compressed digest + footer when the hook rewrites, the untouched original when
it passes through.

Usage:
    python3 bench/run.py                 # print report
    python3 bench/run.py --save FILE     # also write results JSON
    python3 bench/run.py --compare FILE  # show delta vs a saved baseline
"""

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from corpus import SAMPLES, SCENARIOS  # noqa: E402
from tokens import estimate_tokens  # noqa: E402


def _payload(tool: str, command: str, output: str, session: str) -> dict:
    return {
        "session_id": session,
        "tool_name": tool,
        "tool_input": {"command": command},
        "tool_response": {"stdout": output, "stderr": ""},
    }


def _injected_text(original: str, result: dict | None) -> str:
    """The text that reaches the model for this call."""
    if result is None:
        return original
    updated = result["hookSpecificOutput"]["updatedToolOutput"]
    if isinstance(updated, str):
        return updated
    if isinstance(updated, dict):
        return "\n".join(v for v in updated.values() if isinstance(v, str))
    if isinstance(updated, list):
        return "\n".join(
            b.get("text", "") for b in updated if isinstance(b, dict)
        )
    return original


def run() -> dict:
    from ctxslim.hook import process

    rows = {}
    for name, gen in SAMPLES:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["CTXSLIM_STORE"] = tmp
            text = gen()
            result = process(_payload("Bash", f"bench {name}", text, f"bench-{name}"))
            injected = _injected_text(text, result)
            rows[name] = {
                "original_tokens": estimate_tokens(text),
                "injected_tokens": estimate_tokens(injected),
                "original_chars": len(text),
                "injected_chars": len(injected),
            }

    for name, calls in SCENARIOS.items():
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["CTXSLIM_STORE"] = tmp
            orig_total = inj_total = orig_chars = inj_chars = 0
            for tool, command, text in calls:
                result = process(_payload(tool, command, text, f"bench-{name}"))
                injected = _injected_text(text, result)
                orig_total += estimate_tokens(text)
                inj_total += estimate_tokens(injected)
                orig_chars += len(text)
                inj_chars += len(injected)
            rows[f"scenario:{name}"] = {
                "original_tokens": orig_total,
                "injected_tokens": inj_total,
                "original_chars": orig_chars,
                "injected_chars": inj_chars,
            }
    return rows


def report(rows: dict, baseline: dict | None) -> None:
    name_w = max(len(n) for n in rows) + 2
    header = f"{'sample':<{name_w}}{'original':>10}{'injected':>10}{'saved':>8}"
    if baseline:
        header += f"{'baseline':>10}{'vs base':>9}"
    print(header)
    print("-" * len(header))
    tot_o = tot_i = tot_b = 0
    for name, r in rows.items():
        o, i = r["original_tokens"], r["injected_tokens"]
        tot_o += o
        tot_i += i
        saved = 100 * (1 - i / o) if o else 0.0
        line = f"{name:<{name_w}}{o:>10,}{i:>10,}{saved:>7.1f}%"
        if baseline:
            b = baseline.get(name, {}).get("injected_tokens")
            if b:
                tot_b += b
                line += f"{b:>10,}{100 * (1 - i / b):>8.1f}%"
            else:
                line += f"{'—':>10}{'—':>9}"
        print(line)
    print("-" * len(header))
    total = f"{'TOTAL':<{name_w}}{tot_o:>10,}{tot_i:>10,}{100 * (1 - tot_i / tot_o):>7.1f}%"
    if baseline and tot_b:
        total += f"{tot_b:>10,}{100 * (1 - tot_i / tot_b):>8.1f}%"
    print(total)
    if baseline and tot_b:
        print(
            f"\ntokens injected vs baseline: {tot_i:,} / {tot_b:,} "
            f"=> {100 * (1 - tot_i / tot_b):.1f}% fewer tokens"
        )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--save")
    ap.add_argument("--compare")
    args = ap.parse_args()

    rows = run()
    baseline = None
    if args.compare:
        baseline = json.loads(Path(args.compare).read_text())
    report(rows, baseline)
    if args.save:
        Path(args.save).write_text(json.dumps(rows, indent=1))
        print(f"\nsaved: {args.save}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
