"""Real-shaped samples the original corpus missed.

The first corpus was log- and API-heavy. Reviewing real sessions showed the
4k–50k-char outputs that actually reach a PostToolUse hook are just as often
file contents, diffs, search results, diagnostics and listings. Every
generator here is seeded and stdlib-only.
"""

import json
import random

_WORDS = ["order", "invoice", "payment", "customer", "shipment", "refund",
          "ledger", "session", "webhook", "report", "quota", "tenant"]
_VERBS = ["validate", "load", "store", "sync", "render", "compute", "merge",
          "notify", "resolve", "archive", "retry", "export"]


def source_code() -> str:
    """`cat service.py`: a Python module — classes, methods, error handling."""
    rng = random.Random(151)
    out = [
        '"""Order processing service.',
        "",
        "Handles validation, pricing, persistence and notifications. Errors are",
        "raised as ServiceError and logged with the request id.",
        '"""',
        "",
        "import json",
        "import logging",
        "from dataclasses import dataclass",
        "",
        "log = logging.getLogger(__name__)",
        "",
        "",
        "class ServiceError(Exception):",
        '    """Raised when a request cannot be processed."""',
        "",
        "",
    ]
    for c in range(7):
        noun = _WORDS[c].capitalize()
        out += [f"class {noun}Manager:", f'    """Coordinates {_WORDS[c]} state transitions."""', ""]
        out += ["    def __init__(self, repo, clock):", "        self.repo = repo",
                "        self.clock = clock", "        self.failures = 0", ""]
        for m in range(5):
            verb = _VERBS[(c * 5 + m) % len(_VERBS)]
            name = f"{verb}_{_WORDS[c]}_{m}"
            out += [
                f"    def {name}(self, payload, *, strict={rng.choice(['True', 'False'])}):",
                f'        """{verb.capitalize()} one {_WORDS[c]}; raises ServiceError on failure."""',
                "        if not payload:",
                f'            raise ServiceError("empty {_WORDS[c]} payload")',
                "        try:",
                f"            record = self.repo.fetch(payload[\"id\"], limit={rng.randint(10, 500)})",
                "        except KeyError as exc:",
                "            self.failures += 1",
                f'            log.warning("{name}: missing id %s", exc)',
                "            return None",
                f"        total = sum(item.amount for item in record.items) * {rng.uniform(0.5, 2):.2f}",
                f"        if total > {rng.randint(1000, 90000)}:",
                f'            log.error("{name}: total out of range")',
                "            return None",
                "        return self.repo.save(record, total=total, at=self.clock())",
                "",
            ]
        out.append("")
    for f in range(10):
        name = f"{_VERBS[f]}_{_WORDS[-(f % 6) - 1]}_batch"
        out += [
            f"def {name}(rows, *, chunk={rng.choice([50, 100, 250, 500])}):",
            f'    """{_VERBS[f].capitalize()} rows in chunks; failed chunks are retried once."""',
            "    done = 0",
            "    for start in range(0, len(rows), chunk):",
            "        batch = rows[start:start + chunk]",
            "        try:",
            "            done += _apply(batch)",
            "        except ServiceError:",
            '            log.exception("batch failed at offset %d", start)',
            "            done += _apply(batch)  # one retry",
            "    return done",
            "",
            "",
        ]
    out += ["def main(argv=None):", '    """CLI entry point."""',
            "    print(json.dumps({\"status\": \"ok\"}))", "    return 0", ""]
    return "\n".join(out)


def git_diff() -> str:
    """`git show`: commit header + multi-file unified diff."""
    rng = random.Random(161)
    out = [
        "commit 4f2a9c1d7e3b8a6f5c4d3e2f1a0b9c8d7e6f5a4b",
        "Author: Dana Reviewer <dana@example.com>",
        "Date:   Tue Nov 24 14:02:11 2026 +0000",
        "",
        "    Move retry policy into the transport layer",
        "    ",
        "    Retries used to be scattered across callers with inconsistent backoff.",
        "    The transport now owns them; callers pass a RetryPolicy instead.",
        "",
    ]
    files = [f"src/{d}/{n}.py" for d in ("transport", "billing", "orders", "search")
             for n in ("client", "models", "handlers")]
    files += ["tests/test_transport.py", "docs/retries.md"]
    for path in files:
        out += [f"diff --git a/{path} b/{path}",
                f"index {rng.getrandbits(28):07x}..{rng.getrandbits(28):07x} 100644",
                f"--- a/{path}", f"+++ b/{path}"]
        start = rng.randint(5, 40)
        for h in range(rng.randint(1, 3)):
            body = []
            for i in range(rng.randint(6, 22)):
                kind = rng.choice("   +-+ ")
                if kind == "+":
                    body.append(f"+    policy = RetryPolicy(attempts={rng.randint(2, 6)}, backoff={rng.uniform(0.1, 2):.1f})")
                elif kind == "-":
                    body.append(f"-    for attempt in range({rng.randint(2, 6)}):  # ad-hoc retry")
                else:
                    body.append(f"     result = self._send(request_{rng.randint(1, 99)})")
            old_n = sum(1 for ln in body if ln[0] in " -")
            new_n = sum(1 for ln in body if ln[0] in " +")
            out.append(f"@@ -{start},{old_n} +{start},{new_n} @@ def call_{h}(self, request):")
            out += body
            start += len(body) + rng.randint(10, 60)
    out += ["diff --git a/src/transport/retry.py b/src/transport/retry.py",
            "new file mode 100644", "index 0000000..9a1b2c3",
            "--- /dev/null", "+++ b/src/transport/retry.py", "@@ -0,0 +1,90 @@"]
    out += [f"+# retry policy line {i}: jitter={rng.uniform(0, 1):.3f}" for i in range(90)]
    return "\n".join(out)


def grep_output() -> str:
    """`rg -n 'TODO|FIXME'`: path:line:text for 45 files."""
    rng = random.Random(171)
    out = []
    for f in range(38):
        path = f"src/{_WORDS[f % 12]}/{_VERBS[(f * 7) % 12]}_{f:02d}.py"
        line = rng.randint(5, 60)
        for _ in range(rng.randint(2, 18)):
            tag = rng.choice(["TODO", "TODO", "FIXME"])
            who = rng.choice(["alice", "bob", "carol", "dana"])
            what = rng.choice(["handle retries", "remove after migration", "cache this lookup",
                               "validate input", "split this function", "add timeout"])
            out.append(f"{path}:{line}:    # {tag}({who}): {what} #{rng.randint(100, 999)}")
            line += rng.randint(3, 80)
    return "\n".join(out)


def lint_output() -> str:
    """`ruff check --output-format concise`: path:line:col: CODE message."""
    rng = random.Random(181)
    rules = [("E501", "Line too long ({n} > 88)"), ("F401", "`os` imported but unused"),
             ("F841", "Local variable `result` is assigned to but never used"),
             ("B006", "Do not use mutable data structures for argument defaults"),
             ("UP006", "Use `list` instead of `List` for type annotation"),
             ("SIM108", "Use ternary operator instead of `if`-`else`-block"),
             ("E711", "Comparison to `None` should be `cond is None`"),
             ("RET504", "Unnecessary assignment before `return` statement"),
             ("S608", "Possible SQL injection vector through string-based query construction")]
    out = []
    total = 0
    for f in range(28):
        path = f"app/{_WORDS[f % 12]}/{_VERBS[(f * 5) % 12]}_{f:02d}.py"
        line = rng.randint(1, 30)
        for _ in range(rng.randint(3, 20)):
            code, msg = rng.choices(rules, weights=[30, 12, 8, 3, 10, 5, 3, 4, 1])[0]
            out.append(f"{path}:{line}:{rng.randint(1, 80)}: {code} {msg.format(n=rng.randint(89, 140))}")
            line += rng.randint(1, 40)
            total += 1
    out.append(f"Found {total} errors.")
    out.append("[*] 41 fixable with the `--fix` option.")
    return "\n".join(out)


def compiler_errors() -> str:
    """`tsc --noEmit`: path(line,col): error TSxxxx: message."""
    rng = random.Random(191)
    errs = [("TS2345", "Argument of type 'string' is not assignable to parameter of type 'number'."),
            ("TS2322", "Type 'undefined' is not assignable to type 'User'."),
            ("TS2339", "Property 'tenantId' does not exist on type 'Session'."),
            ("TS7006", "Parameter 'event' implicitly has an 'any' type."),
            ("TS2554", "Expected 2 arguments, but got 1."),
            ("TS18048", "'config.retry' is possibly 'undefined'."),
            ("TS2307", "Cannot find module '@app/legacy-auth' or its corresponding type declarations.")]
    out = []
    total = 0
    for f in range(30):
        path = f"src/{_WORDS[f % 12]}/{_VERBS[(f * 3) % 12].capitalize()}{f:02d}.tsx"
        line = rng.randint(3, 40)
        for _ in range(rng.randint(2, 14)):
            code, msg = rng.choices(errs, weights=[25, 20, 18, 12, 8, 6, 1])[0]
            out.append(f"{path}({line},{rng.randint(1, 60)}): error {code}: {msg}")
            line += rng.randint(2, 50)
            total += 1
    out += ["", f"Found {total} errors in 30 files."]
    return "\n".join(out)


def markdown_doc() -> str:
    """A long design doc: headings, wrapped paragraphs, lists, code fences."""
    rng = random.Random(201)
    out = ["# Ingestion Pipeline Runbook", "",
           "This runbook covers day-two operations for the ingestion pipeline: how",
           "batches flow, what each alert means, and how to recover from failures.", ""]
    sections = ["Architecture overview", "Batch lifecycle", "Alert: consumer lag",
                "Alert: dead-letter growth", "Alert: schema drift", "Backfills",
                "Replaying a partition", "Scaling workers", "Credentials rotation",
                "Disaster recovery", "Known failure modes", "On-call handoff",
                "Capacity planning", "Cost controls", "Decommissioning a source",
                "Escalation contacts"]
    for i, title in enumerate(sections):
        out += [f"## {title}", ""]
        for _ in range(rng.randint(2, 4)):
            for _ in range(rng.randint(3, 6)):
                out.append(" ".join(rng.choice(
                    ["the", "worker", "partition", "offset", "batch", "is", "retried", "when",
                     "lag", "exceeds", "threshold", "and", "checkpoint", "commits", "after",
                     "each", "flush", "to", "avoid", "duplicate", "writes", "downstream"])
                    for _ in range(rng.randint(10, 13))))
            out.append("")
        out += ["- check the dashboard panel for this section first",
                f"- page the owner if it persists longer than {rng.randint(5, 45)} minutes", ""]
        if i % 4 == 0:
            out += ["```bash", f"pipectl status --section {i}", "```", ""]
    out += ["Escalate to the storage team if recovery exceeds the four hour objective.", ""]
    return "\n".join(out)


def ndjson_logs(n: int = 185) -> str:
    """Structured JSON-lines service logs with a handful of real errors."""
    rng = random.Random(211)
    errors = {
        n * 31 // 180: "upstream timeout calling billing-service after 5000ms",
        n * 31 // 180 + 1: "upstream timeout calling billing-service after 5000ms",
        n * 90 // 180: "failed to decode message: unexpected end of JSON input",
        n * 141 // 180: "connection pool exhausted (max=50)",
        n * 141 // 180 + 1: "connection pool exhausted (max=50)",
        n * 166 // 180: "permission denied writing /var/spool/ingest/part-0042",
    }
    out = []
    for i in range(n):
        ts = f"2026-11-24T09:{i // 60:02d}:{i % 60:02d}.{rng.randint(0, 999):03d}Z"
        rec = {"ts": ts, "level": "info", "service": rng.choice(["api", "api", "worker"]),
               "msg": "request completed", "path": rng.choice(["/v1/items", "/v1/orders", "/healthz"]),
               "status": 200, "duration_ms": rng.randint(2, 180)}
        if i in errors:
            rec.update(level="error", msg=errors[i], status=500)
        elif rng.random() < 0.01:
            rec.update(level="warn", msg="slow request", duration_ms=rng.randint(900, 4000))
        out.append(json.dumps(rec))
    return "\n".join(out)


def ansi_progress() -> str:
    """Installer output with ANSI colour codes and \\r progress redraws."""
    rng = random.Random(221)
    green, yellow, reset = "\x1b[32m", "\x1b[33m", "\x1b[0m"
    pkgs = ["numpy-2.1.3", "pandas-2.2.3", "torch-2.5.1", "scipy-1.14.1", "pyarrow-18.0.0",
            "transformers-4.46.2"]
    out = []
    for pkg in pkgs:
        size = rng.uniform(5, 800)
        out.append(f"Collecting {pkg.split('-')[0]}")
        out.append(f"  Downloading {pkg}-cp311-manylinux_2_17_x86_64.whl ({size:.1f} MB)")
        frames = []
        for step in range(1, 41):
            done = size * step / 40
            bar = "━" * step + " " * (40 - step)
            frames.append(f"     {green}{bar}{reset} {done:.1f}/{size:.1f} MB {rng.uniform(20, 90):.1f} MB/s eta 0:00:{40 - step:02d}")
        out.append("\r".join(frames))
    out.append(f"{yellow}WARNING: The script f2py is installed in '/home/ci/.local/bin' which is not on PATH.{reset}")
    out.append("Installing collected packages: " + ", ".join(p.split("-")[0] for p in pkgs))
    out.append(f"{green}Successfully installed {' '.join(pkgs)}{reset}")
    return "\n".join(out)


def midsize_json() -> str:
    """60 feature flags, pretty-printed (~9k chars): small enough to keep whole."""
    rng = random.Random(231)
    flags = []
    for i in range(60):
        flags.append({
            "key": f"{_WORDS[i % 12]}-{_VERBS[(i * 5) % 12]}-v{i % 4 + 1}",
            "enabled": rng.random() > 0.3,
            "rollout": rng.choice([0, 5, 25, 50, 100]),
            "owner": rng.choice(["platform", "growth", "payments", "search"]),
            "updated": f"2026-{rng.randint(1, 11):02d}-{rng.randint(1, 28):02d}",
        })
    return json.dumps({"environment": "production", "flags": flags}, indent=2)


def paths_midsize() -> str:
    """`git ls-files`: ~380 repo paths (~13k chars)."""
    rng = random.Random(241)
    out = []
    for top in ("src", "tests", "docs", "scripts"):
        for pkg in _WORDS[: 8 if top in ("src", "tests") else 3]:
            for _ in range(rng.randint(4, 22)):
                ext = {"src": ".py", "tests": ".py", "docs": ".md", "scripts": ".sh"}[top]
                prefix = "test_" if top == "tests" else ""
                out.append(f"{top}/{pkg}/{prefix}{rng.choice(_VERBS)}_{rng.getrandbits(12):03x}{ext}")
    return "\n".join(sorted(set(out)))


SAMPLES = [
    ("source_code", source_code, "Bash"),
    ("git_diff", git_diff, "Bash"),
    ("grep_output", grep_output, "Bash"),
    ("lint_output", lint_output, "Bash"),
    ("compiler_errors", compiler_errors, "Bash"),
    ("markdown_doc", markdown_doc, "mcp"),
    ("ndjson_logs", ndjson_logs, "Bash"),
    ("ansi_progress", ansi_progress, "Bash"),
    ("midsize_json", midsize_json, "mcp"),
    ("paths_midsize", paths_midsize, "Bash"),
]
