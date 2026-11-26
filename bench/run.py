"""Benchmark: tokens ctxslim injects into Claude's context, and what survives.

Feeds the corpus through the real PostToolUse hook (`ctxslim.hook.process`)
against an isolated store, and measures what actually lands in context: the
digest when the hook rewrites, the untouched original when it passes through.

Two numbers per sample:
  tokens     estimated tokens injected (lower is better)
  retention  share of fidelity probes still present (higher is better; see
             probes.py)

Usage:
    python3 bench/run.py                          # report for this checkout
    python3 bench/run.py --save FILE              # also write results JSON
    python3 bench/run.py --compare FILE [...]     # deltas vs saved results
    python3 bench/run.py --src PATH --save FILE   # measure another checkout's src/
"""

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from corpus import OVERSIZE, SAMPLES as LOG_SAMPLES, SCENARIOS  # noqa: E402
from probes import retention  # noqa: E402
from shapes import SAMPLES as SHAPE_SAMPLES  # noqa: E402
from tokens import estimate_tokens  # noqa: E402

SAMPLES = LOG_SAMPLES + SHAPE_SAMPLES

# Claude Code's own limits (tools reference, "Output limits"): Bash reads back
# ~30,000 chars; a larger valid result reaches the model as a saved-file path
# plus a preview of the first 2,000 chars. The hook only ever sees the
# read-back window. Modelled here so "no hook" is what the model would really
# get, not the raw size of a giant output.
BASH_READBACK = 30_000
PREVIEW = 2_000
NOTICE = "Output too large. Full output saved to: <session>/tool-results/<id>.txt\n\nPreview (first 2KB):\n"


def _payload(tool: str, command: str, output: str, session: str) -> dict:
    if tool == "Bash":
        return {
            "session_id": session,
            "hook_event_name": "PostToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "tool_response": {"stdout": output[:BASH_READBACK], "stderr": "",
                              "interrupted": False, "isImage": False},
        }
    return {
        "session_id": session,
        "hook_event_name": "PostToolUse",
        "tool_name": "mcp__api__fetch",
        "tool_input": {"query": command},
        "tool_response": [{"type": "text", "text": output}],
    }


def _hook_text(seen: str, result: dict | None) -> str:
    """Text the hook hands back for this call (or what it was given)."""
    if result is None:
        return seen
    updated = result["hookSpecificOutput"]["updatedToolOutput"]
    if isinstance(updated, str):
        return updated
    if isinstance(updated, dict):
        return "\n".join(v for v in updated.values() if isinstance(v, str))
    if isinstance(updated, list):
        return "\n".join(b.get("text", "") for b in updated if isinstance(b, dict))
    return seen


def _delivered(tool: str, original: str, hook_text: str | None) -> str:
    """What reaches the model, given the harness limits. `hook_text=None`
    models no hook at all."""
    text = original if hook_text is None else hook_text
    if tool == "Bash" and len(original) > BASH_READBACK:
        return NOTICE + text[:PREVIEW]
    return text


def _measure(process, tool: str, command: str, text: str, session: str) -> tuple[str, str]:
    payload = _payload(tool, command, text, session)
    seen = payload["tool_response"]["stdout"] if tool == "Bash" else text
    result = process(payload)
    return _delivered(tool, text, None), _delivered(tool, text, _hook_text(seen, result))


def run() -> dict:
    from ctxslim.hook import process

    rows = {}
    for group, samples in (("", SAMPLES), ("oversize:", OVERSIZE)):
        for name, gen, tool in samples:
            with tempfile.TemporaryDirectory() as tmp:
                os.environ["CTXSLIM_STORE"] = tmp
                text = gen()
                plain, injected = _measure(process, tool, f"bench {name}", text, f"bench-{name}")
                hit, total = retention(name, text, injected)
                rows[group + name] = {
                    "original_tokens": estimate_tokens(plain),
                    "injected_tokens": estimate_tokens(injected),
                    "probes_hit": hit,
                    "probes_total": total,
                }

    for name, calls in SCENARIOS.items():
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["CTXSLIM_STORE"] = tmp
            seen, plain_total = [], 0
            for tool, command, text in calls:
                plain, injected = _measure(process, tool, command, text, f"bench-{name}")
                seen.append(injected)
                plain_total += estimate_tokens(plain)
            hit, total = retention(f"scenario:{name}", [c[2] for c in calls], "\n".join(seen))
            rows[f"scenario:{name}"] = {
                "original_tokens": plain_total,
                "injected_tokens": sum(estimate_tokens(s) for s in seen),
                "probes_hit": hit,
                "probes_total": total,
            }
    return rows


def _pct(hit: int, total: int) -> str:
    return f"{100 * hit / total:.0f}%" if total else "—"


def report(rows: dict, baselines: list[tuple[str, dict]]) -> None:
    name_w = max(len(n) for n in rows) + 2
    header = f"{'sample':<{name_w}}{'no hook':>10}{'tokens':>8}{'kept':>6}"
    for label, _ in baselines:
        header += f" |{label + ' tok':>10}{'kept':>6}{'Δtok':>8}"
    print(header)
    print("-" * len(header))
    tot = {"o": 0, "i": 0, "h": 0, "p": 0}
    btot = [{"i": 0, "h": 0, "p": 0, "mine": 0} for _ in baselines]
    for name, r in rows.items():
        o, i = r["original_tokens"], r["injected_tokens"]
        counted = not name.startswith("oversize:")  # shown, not part of the headline
        if counted:
            tot["o"] += o
            tot["i"] += i
            tot["h"] += r["probes_hit"]
            tot["p"] += r["probes_total"]
        line = f"{name:<{name_w}}{o:>10,}{i:>8,}{_pct(r['probes_hit'], r['probes_total']):>6}"
        for k, (_, base) in enumerate(baselines):
            b = base.get(name)
            if not b:
                line += f" |{'—':>10}{'—':>6}{'—':>8}"
                continue
            bi = b["injected_tokens"]
            if counted:
                btot[k]["i"] += bi
                btot[k]["mine"] += i
                btot[k]["h"] += b.get("probes_hit", 0)
                btot[k]["p"] += b.get("probes_total", 0)
            line += (f" |{bi:>10,}{_pct(b.get('probes_hit', 0), b.get('probes_total', 0)):>6}"
                     f"{100 * (i / bi - 1):>+7.0f}%")
        print(line)
    print("-" * len(header))
    line = f"{'TOTAL':<{name_w}}{tot['o']:>10,}{tot['i']:>8,}{_pct(tot['h'], tot['p']):>6}"
    for bt in btot:
        line += (f" |{bt['i']:>10,}{_pct(bt['h'], bt['p']):>6}"
                 f"{100 * (bt['mine'] / bt['i'] - 1) if bt['i'] else 0:>+7.0f}%")
    print(line)
    print(f"\nthis checkout: {tot['i']:,} tokens injected vs {tot['o']:,} with no hook "
          f"({100 * (1 - tot['i'] / tot['o']):.1f}% fewer); "
          f"{tot['h']}/{tot['p']} probes retained ({_pct(tot['h'], tot['p'])})")
    print("(totals cover outputs the harness would inline; 'oversize' rows are shown for reference)")
    for (label, _), bt in zip(baselines, btot):
        if bt["i"]:
            print(f"vs {label}: {100 * (1 - bt['mine'] / bt['i']):.1f}% fewer tokens "
                  f"({bt['mine']:,} vs {bt['i']:,}); retention {_pct(tot['h'], tot['p'])} "
                  f"vs {_pct(bt['h'], bt['p'])}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--save")
    ap.add_argument("--compare", action="append", default=[])
    ap.add_argument("--src", default=str(HERE.parent / "src"),
                    help="src/ directory of the ctxslim checkout to measure")
    args = ap.parse_args()
    sys.path.insert(0, args.src)

    rows = run()
    baselines = [(Path(p).stem.replace("baseline_", ""), json.loads(Path(p).read_text()))
                 for p in args.compare]
    report(rows, baselines)
    if args.save:
        Path(args.save).write_text(json.dumps(rows, indent=1) + "\n")
        print(f"\nsaved: {args.save}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
