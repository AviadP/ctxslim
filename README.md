# ctxslim

Safe, deterministic, **reversible** context compression for Claude Code tool outputs.

When a Bash command or MCP tool returns a huge dump (logs, JSON, file listings), a
PostToolUse hook replaces it in-context with a compact digest — uniform JSON arrays
rendered as tables, repeated log lines summarized with counts, errors and tracebacks
always kept verbatim, reruns of the same command reduced to a diff — plus a footer
telling Claude (and you) how to retrieve the full original from a local store.

Inspired by [Headroom](https://github.com/chopratejas/headroom), minus everything
heavy or risky: no ML models, no network access ever, no proxy in your request path.
Python stdlib only — zero dependencies.

## Safety properties

- **Reversible** — the original is saved to `~/.ctxslim/store/` *before* compression;
  `slim get <id>` returns it byte-identical. TTL cleanup (default 24h).
- **Fail-open** — any error in the hook → exit 0 with no output → Claude Code uses
  the untouched original. The hook can never break a session.
- **Threshold-gated** — output under 4,000 chars (or where compression saves <20%)
  passes through byte-identical. (Outputs over 1,500 chars are still stored, so a
  later rerun of the same command can be reduced to a diff — see below.)
- **Error-preserving** — lines matching error/warn/traceback patterns are kept
  verbatim, including their indented continuation (stack frames), bounded per
  repeating pattern rather than dropped.
- **Deterministic & cache-friendly** — store ids are content hashes, digests contain
  no timestamps or randomness: identical tool output always produces a byte-identical
  digest. Stable bytes keep Anthropic prompt-cache prefixes reusable across retries
  and sessions — savings on top of the token cuts, still with zero network access.
- **Session-scoped dedup** — repeat references and diffs are only ever emitted
  against output that already appeared *in the same session*, so the model has
  always seen what a reference points to.
- **No self-interference** — output of `slim` retrieval commands is never re-compressed.

## Install

Requires Python ≥ 3.10. No dependencies.

```bash
git clone https://github.com/AviadP/ctxslim.git ~/ctxslim
cd ~/ctxslim
python3 -m venv .venv          # use python3.11+ if your default python3 is older
.venv/bin/pip install -e .
```

## Enable the Claude Code hook

Add to `~/.claude/settings.json` (or a project's `.claude/settings.json` to scope
it). Use the **absolute** venv path so the hook works regardless of PATH —
replace `/ABSOLUTE/PATH/TO` with where you cloned it:

```json
{
  "hooks": {
    "PostToolUse": [
      {
        "matcher": "Bash",
        "hooks": [{ "type": "command", "command": "/ABSOLUTE/PATH/TO/ctxslim/.venv/bin/slim hook", "timeout": 10 }]
      },
      {
        "matcher": "mcp__.*",
        "hooks": [{ "type": "command", "command": "/ABSOLUTE/PATH/TO/ctxslim/.venv/bin/slim hook", "timeout": 10 }]
      }
    ]
  }
}
```

Hooks load at session start, so restart your Claude Code session after adding them.
Disable any time by removing those entries.

**How it plays with Claude Code's own limits:** Claude Code truncates Bash output
at ~30k chars *before* hooks run, so for Bash the hook covers the 4k–30k range and
turns blind truncation into structured, recoverable elision. MCP tool outputs are
passed to the hook in full — that's where the biggest savings live.

## CLI

```bash
<command> | slim              # pipe mode: compress + store, print digest
slim get <id>                 # full original, byte-identical
slim grep <id> <regex>        # search the original without re-dumping it
slim lines <id> 100-200       # 1-based inclusive line range
slim ls                       # stored originals (id, age, size, source)
slim clean                    # purge expired entries (also runs opportunistically)
```

Example digest footer appended to every compressed output:

```
[ctxslim: 154,670→649 chars; full: slim get 11b47079 | slim grep 11b47079 <regex> | slim lines 11b47079 A-B]
```

## Configuration (env vars)

| Variable | Default | Meaning |
|---|---|---|
| `CTXSLIM_THRESHOLD` | `4000` | chars below which output passes through untouched |
| `CTXSLIM_TTL` | `86400` | seconds before stored originals are purged |
| `CTXSLIM_STORE` | `~/.ctxslim/store` | where originals are kept |

## Compression strategies

Applied in order; the first that fits wins. All rewrites are representation-level:
the same information in fewer tokens, never silent information loss.

| Input | Strategy | What happens |
|---|---|---|
| Byte-identical repeat of output already seen this session | `dup` | replaced by a one-line reference (`… identical to an earlier result — slim get <id>`) |
| Near-identical rerun of the same command this session | `diff` | replaced by a unified diff vs the previous output — usually exactly the question a rerun asks. Only used when the diff is much smaller than the digest it replaces |
| Valid JSON | `json` | compact separators (pretty-print costs tokens for zero information); arrays ≥12 uniform flat objects become TSV-style tables — keys stated once, first 8 + last 3 rows (tables are only used when the cells hold real values, never `{N keys}` placeholders); irregular arrays sampled 5+2 with a schema marker; sha256/hex digests and base64 blobs clipped to a recognizable prefix + length |
| Many short lines | `log` | pattern-frequency digest: head/tail window + every error/warning (with stack-frame continuation, bounded per pattern) in order, then the top repeating patterns with counts (`×3215  … heartbeat ok seq=0`). Non-repetitive line output (commit lists etc.) falls back to a plain head-40/tail-15 window |
| Everything else | `text` | head 60 + tail 20 lines with `[… N lines omitted …]`; structureless blobs (minified bundles, encoded dumps) get a tight char budget instead |

## Token efficiency

`bench/` contains a deterministic, stdlib-only benchmark: 13 realistic tool
outputs (API JSON, kubectl, pytest, npm, access/app logs, file listings,
minified JS, base64 payloads, git log, CSV, docker build) plus 3 session
scenarios (test rerun, kubectl poll, identical rerun), measured with a local
BPE-approximating token estimator. No network involved.

```bash
python3 bench/run.py --compare bench/baseline.json
```

Against the v0.1 baseline (`bench/baseline.json`), the current digests inject
**50.7% fewer tokens** (23.5k vs 47.6k) at equal-or-better fidelity — every
sample is at-or-below its baseline cost, and digests now carry pattern counts,
more table rows, and rerun diffs the old format didn't have. Biggest wins:
repeated invocations (−53% to −74%), hex/base64-heavy JSON (−29% to −72%),
and log-like output with repeating structure (−25% to −79%).

## Non-goals (v1)

No ML/semantic compression, no LLM calls, no proxy mode, no secret redaction,
no conversation-history compaction (Claude Code already does that).

## Tests

```bash
.venv/bin/python -m pytest
```
