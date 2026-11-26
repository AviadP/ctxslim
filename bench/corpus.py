"""Deterministic, realistic tool-output corpus for benchmarking ctxslim.

Every generator is seeded, stdlib-only, and models a shape of output that
Claude Code sessions actually run into: pretty-printed and compact JSON APIs,
kubectl dumps, package-manager logs, pytest runs, access logs, file listings,
minified bundles, base64 payloads, CSV exports, docker builds.

`SAMPLES` are single tool outputs. `SCENARIOS` are sequences of repeated calls
in one session (reruns and polls), where near-duplicate outputs dominate real
agent workloads.
"""

import base64
import json
import random
import zlib

FIRST = ["alice", "bob", "carol", "dave", "erin", "frank", "grace", "heidi",
         "ivan", "judy", "mallory", "niaj", "olivia", "peggy", "rupert", "sybil"]
LAST = ["smith", "jones", "chen", "garcia", "kim", "patel", "mueller", "rossi",
        "tanaka", "novak", "silva", "haddad", "olsen", "kowalski", "dubois", "moretti"]
DOMAINS = ["example.com", "corp.internal", "mail.test", "dev.local"]
STATUSES = ["active", "active", "active", "pending", "suspended"]
ENDPOINTS = ["/api/v1/users", "/api/v1/orders", "/health", "/metrics",
             "/api/v1/items", "/login", "/static/app.js", "/api/v1/search"]


def pretty_api_json(n: int = 120) -> str:
    """`curl … | jq .` style: pretty-printed uniform user records."""
    rng = random.Random(101)
    users = []
    for i in range(n):
        first, last = rng.choice(FIRST), rng.choice(LAST)
        users.append({
            "id": 10000 + i,
            "username": f"{first}.{last}{i}",
            "email": f"{first}.{last}{i}@{rng.choice(DOMAINS)}",
            "status": rng.choice(STATUSES),
            "role": rng.choice(["admin", "editor", "viewer", "viewer", "viewer"]),
            "created_at": f"2025-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}T{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}:00Z",
            "last_login": f"2026-08-{rng.randint(1, 19):02d}T{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}:11Z",
            "mfa_enabled": rng.random() > 0.4,
            "login_count": rng.randint(0, 5000),
            "org_id": rng.randint(1, 40),
        })
    doc = {"total": n, "page": 1, "per_page": n, "users": users}
    return json.dumps(doc, indent=2)


def compact_api_json(n: int = 250) -> str:
    """Single-line compact JSON as APIs return it: event stream page."""
    rng = random.Random(202)
    events = []
    for i in range(n):
        events.append({
            "event_id": f"evt_{rng.getrandbits(48):012x}",
            "type": rng.choice(["push", "pull_request", "issue_comment", "release"]),
            "actor": rng.choice(FIRST),
            "repo": f"org/{rng.choice(['api', 'web', 'infra', 'docs'])}",
            "created_at": f"2026-08-19T{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}:{rng.randint(0, 59):02d}Z",
            "payload_size": rng.randint(200, 9000),
        })
    return json.dumps({"events": events, "next_cursor": "eyJvZmZzZXQiOjcwMH0"})


def kubectl_pods_json(seed: int = 303, phase_flip: int = -1, n: int = 14) -> str:
    """`kubectl get pods -o json`: deep nesting, hex image digests, noise."""
    rng = random.Random(seed)
    items = []
    for i in range(n):
        name = f"{rng.choice(['api', 'worker', 'cache', 'ingest'])}-{rng.getrandbits(40):010x}-{rng.getrandbits(20):05x}"[:40]
        phase = "Running" if i != phase_flip else "CrashLoopBackOff"
        items.append({
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {
                "name": name,
                "namespace": rng.choice(["default", "prod", "staging"]),
                "labels": {"app": name.split("-")[0], "pod-template-hash": f"{rng.getrandbits(40):010x}"},
                "annotations": {
                    "kubectl.kubernetes.io/last-applied-configuration":
                        json.dumps({"spec": {"replicas": rng.randint(1, 5), "image": f"registry.local/{name.split('-')[0]}:v1.{rng.randint(0, 30)}"}}),
                },
                "creationTimestamp": f"2026-08-{rng.randint(1, 18):02d}T04:00:00Z",
                "uid": f"{rng.getrandbits(128):032x}",
            },
            "spec": {
                "containers": [{
                    "name": name.split("-")[0],
                    "image": f"registry.local/{name.split('-')[0]}@sha256:{rng.getrandbits(256):064x}",
                    "resources": {"requests": {"cpu": "100m", "memory": "256Mi"}},
                }],
                "nodeName": f"node-{rng.randint(1, 8)}",
            },
            "status": {
                "phase": phase,
                "podIP": f"10.{rng.randint(0, 255)}.{rng.randint(0, 255)}.{rng.randint(1, 254)}",
                "startTime": f"2026-08-{rng.randint(1, 18):02d}T04:01:00Z",
                "conditions": [
                    {"type": t, "status": "True", "lastTransitionTime": "2026-08-18T04:01:30Z"}
                    for t in ["Initialized", "Ready", "ContainersReady", "PodScheduled"]
                ],
                "containerStatuses": [{
                    "name": name.split("-")[0],
                    "ready": phase == "Running",
                    "restartCount": 0 if phase == "Running" else 7,
                    "imageID": f"registry.local/{name.split('-')[0]}@sha256:{rng.getrandbits(256):064x}",
                    "containerID": f"containerd://{rng.getrandbits(256):064x}",
                }],
            },
        })
    return json.dumps({"apiVersion": "v1", "kind": "List", "items": items}, indent=2)


def npm_install_log(n: int = 300) -> str:
    rng = random.Random(404)
    lines = []
    deprecated = [
        ("inflight@1.0.6", "This module is not supported, and leaks memory."),
        ("glob@7.2.3", "Glob versions prior to v9 are no longer supported"),
        ("rimraf@3.0.2", "Rimraf versions prior to v4 are no longer supported"),
        ("abab@2.0.6", "Use your platform's native atob() and btoa() methods instead"),
        ("domexception@4.0.0", "Use your platform's native DOMException instead"),
    ]
    for pkg, why in deprecated:
        lines.append(f"npm warn deprecated {pkg}: {why}")
    for i in range(n):
        scope = rng.choice(["", "@babel/", "@types/", "@eslint/"])
        pkg = rng.choice(["core", "helpers", "runtime", "parser", "traverse", "node",
                          "react", "estree", "utils", "visitor-keys", "scope-manager"])
        lines.append(
            f"npm http fetch GET 200 https://registry.npmjs.org/{scope}{pkg} {rng.randint(3, 400)}ms (cache miss)"
        )
    lines.append("")
    lines.append("added 1284 packages, and audited 1285 packages in 42s")
    lines.append("")
    lines.append("212 packages are looking for funding")
    lines.append("  run `npm fund` for details")
    lines.append("")
    lines.append("3 vulnerabilities (2 moderate, 1 high)")
    lines.append("")
    lines.append("To address issues that do not require attention, run:")
    lines.append("  npm audit fix")
    return "\n".join(lines)


def pytest_output(seed: int = 505, fixed: bool = False) -> str:
    """Full pytest run: dots, failures with tracebacks, summary.

    With fixed=True, one failure is resolved and timings shift — the shape of a
    rerun after an attempted fix.
    """
    rng = random.Random(seed)
    lines = [
        "============================= test session starts ==============================",
        "platform linux -- Python 3.11.15, pytest-8.3.4, pluggy-1.5.0",
        "rootdir: /home/user/webapp",
        "configfile: pyproject.toml",
        "plugins: cov-6.0.0, mock-3.14.0, asyncio-0.24.0",
        "collected 468 items",
        "",
    ]
    # Collection order, dot patterns, and progress percentages are stable
    # across reruns (pytest re-collects deterministically); only failing
    # positions, timings, and captured output change run to run.
    stable = random.Random(9000)
    mods = ["auth", "billing", "orders", "search", "users", "webhooks", "exports", "admin"]
    done = 0
    counts = {mod: stable.randint(30, 90) for mod in mods}
    total_items = sum(counts.values())
    for mod in mods:
        n = counts[mod]
        dots = "".join(stable.choice("..........s") for _ in range(n))
        if mod == "search" and not fixed:
            dots = dots[: n // 2] + "F" + dots[n // 2 + 1 :]
        done += n
        lines.append(f"tests/test_{mod}.py {dots}{'':>4}[{100 * done // total_items:3d}%]")
    failures = [("billing", "test_prorated_refund"), ("orders", "test_bulk_cancel")]
    if not fixed:
        failures.append(("search", "test_facet_pagination"))
    lines.append("")
    lines.append("=================================== FAILURES ===================================")
    for mod, test in failures:
        # A given failing test fails the same way on a rerun: assertion values
        # and line numbers are stable (keyed to the test), while captured
        # output ids and timings vary per run.
        per_test = random.Random(zlib.crc32(test.encode()))
        ms = per_test.randint(100, 999)
        lines += [
            f"_________________________________ {test} _________________________________",
            "",
            f"    def {test}(client, db_session):",
            f"        resp = client.post('/api/{mod}/process', json=PAYLOAD)",
            "        assert resp.status_code == 200",
            f">       assert resp.json()['total'] == expected_total",
            f"E       AssertionError: assert {ms} == {ms + 50}",
            f"E        +  where {ms} = <Response [200]>.json()['total']",
            "",
            f"tests/test_{mod}.py:{per_test.randint(40, 400)}: AssertionError",
            "---------------------------- Captured stdout call -----------------------------",
            f"processing batch id={rng.randint(1000, 9999)} rows={rng.randint(10, 500)}",
            "",
        ]
    lines.append("=========================== short test summary info ============================")
    for mod, test in failures:
        lines.append(f"FAILED tests/test_{mod}.py::{test} - AssertionError: assert mismatch")
    total_fail = len(failures)
    lines.append(
        f"================= {total_fail} failed, {465 - total_fail} passed, 3 skipped in {rng.uniform(20, 60):.2f}s ================="
    )
    return "\n".join(lines)


def access_log(n: int = 240) -> str:
    rng = random.Random(606)
    lines = []
    for i in range(n):
        ip = f"{rng.randint(1, 250)}.{rng.randint(0, 255)}.{rng.randint(0, 255)}.{rng.randint(1, 254)}"
        ep = rng.choice(ENDPOINTS)
        status = 500 if rng.random() < 0.01 else rng.choice([200, 200, 200, 200, 301, 404])
        size = rng.randint(120, 48000)
        ms = rng.randint(1, 900)
        lines.append(
            f'{ip} - - [19/Aug/2026:14:{i // 60 % 60:02d}:{i % 60:02d} +0000] '
            f'"GET {ep} HTTP/1.1" {status} {size} "-" "Mozilla/5.0" {ms}ms'
        )
    return "\n".join(lines)


def app_log(n: int = 500) -> str:
    rng = random.Random(707)
    lines = ["2026-08-19 09:14:02 INFO starting ingest batch 4411"]
    errors_at = {n * 8 // 45, n * 24 // 45, n * 24 // 45 + 1, n * 39 // 45}
    for i in range(n):
        if i in errors_at:
            if i == n * 24 // 45 + 1:
                lines += [
                    "2026-08-19 09:31:07 ERROR Traceback (most recent call last):",
                    '  File "/app/ingest/worker.py", line 214, in flush',
                    "    conn.commit()",
                    "psycopg2.OperationalError: server closed the connection unexpectedly",
                ]
            else:
                lines.append(f"2026-08-19 09:{i // 200:02d}:{i % 60:02d} ERROR connection reset by peer (attempt {rng.randint(1, 3)}/3)")
        elif rng.random() < 0.3:
            lines.append(f"2026-08-19 09:{i // 200:02d}:{i % 60:02d} INFO heartbeat ok seq={i}")
        else:
            lines.append(f"2026-08-19 09:{i // 200:02d}:{i % 60:02d} DEBUG processed record id={rng.randint(10 ** 6, 10 ** 7)} in {rng.randint(1, 40)}ms")
    lines.append("2026-08-19 09:59:01 INFO shutting down")
    return "\n".join(lines)


def file_listing(per: int = 11) -> str:
    rng = random.Random(808)
    pkgs = ["lodash", "react-dom", "webpack", "babel-core", "eslint", "jest",
            "typescript", "vite", "postcss", "tailwind"]
    lines = []
    for pkg in pkgs:
        for sub in ["lib", "dist", "src", "es"]:
            for i in range(per):
                name = rng.choice(["index", "utils", "helpers", "main", "core", "types", "config"])
                ext = rng.choice([".js", ".js", ".d.ts", ".js.map", ".json"])
                lines.append(f"./node_modules/{pkg}/{sub}/{name}-{rng.getrandbits(16):04x}{ext}")
    return "\n".join(sorted(lines))


def minified_js(n: int = 500) -> str:
    rng = random.Random(909)
    parts = []
    for i in range(n):
        f = f"function {chr(97 + i % 26)}{i}(e,t,n){{return e[{rng.randint(0, 9)}]?t.call(this,n):void 0}}"
        parts.append(f)
    return "!function(){" + ";".join(parts) + "}();"


def base64_json(k: int = 4) -> str:
    rng = random.Random(111)
    docs = []
    for i in range(k):
        blob = base64.b64encode(rng.randbytes(9000)).decode()
        docs.append({
            "attachment_id": f"att_{i:04d}",
            "filename": f"scan-{i}.png",
            "content_type": "image/png",
            "size": 9000,
            "data": blob,
        })
    return json.dumps({"message_id": "msg_8842", "attachments": docs})


def git_log_output(n: int = 420) -> str:
    rng = random.Random(121)
    verbs = ["fix", "add", "refactor", "bump", "remove", "update", "test", "docs"]
    areas = ["auth", "ci", "api", "deps", "ui", "build", "core", "docs"]
    lines = []
    for i in range(n):
        sha = f"{rng.getrandbits(160):040x}"[:9]
        lines.append(f"{sha} {rng.choice(verbs)}({rng.choice(areas)}): {rng.choice(['handle', 'support', 'avoid', 'improve'])} {rng.choice(['edge case', 'timeout', 'retry logic', 'null check', 'pagination', 'cache key'])} #{rng.randint(100, 9999)}")
    return "\n".join(lines)


def csv_export(n: int = 380) -> str:
    rng = random.Random(131)
    lines = ["order_id,customer,sku,qty,unit_price,currency,status,created_at"]
    for i in range(n):
        lines.append(
            f"ORD-{100000 + i},{rng.choice(FIRST)}-{rng.randint(1, 999)},SKU-{rng.randint(1000, 9999)},"
            f"{rng.randint(1, 12)},{rng.uniform(3, 400):.2f},USD,{rng.choice(['paid', 'paid', 'refunded', 'pending'])},"
            f"2026-{rng.randint(1, 8):02d}-{rng.randint(1, 28):02d}"
        )
    return "\n".join(lines)


def docker_build() -> str:
    rng = random.Random(141)
    lines = ["#1 [internal] load build definition from Dockerfile", "#1 DONE 0.1s", ""]
    step = 2
    for stage in ["base", "deps", "build", "runtime"]:
        lines.append(f"#{step} [{stage} 1/4] FROM docker.io/library/python:3.11-slim@sha256:{rng.getrandbits(256):064x}")
        for i in range(40):
            layer = f"{rng.getrandbits(48):012x}"
            pct = min(100, i * 3)
            lines.append(f"#{step} sha256:{layer} {rng.randint(1, 90)}.{rng.randint(0, 99):02d}MB / {rng.randint(90, 120)}MB {pct}% extracting")
        lines.append(f"#{step} DONE {rng.uniform(1, 30):.1f}s")
        lines.append("")
        step += 1
    lines.append("#7 exporting to image")
    lines.append(f"#7 writing image sha256:{rng.getrandbits(256):064x} done")
    lines.append("#7 DONE 2.4s")
    return "\n".join(lines)


# (name, generator, tool). JSON APIs arrive through MCP tools (inline up to
# ~50k chars); everything else is Bash output (read back up to ~30k chars).
SAMPLES = [
    ("pretty_api_json", pretty_api_json, "mcp"),
    ("compact_api_json", compact_api_json, "mcp"),
    ("kubectl_pods_json", kubectl_pods_json, "Bash"),
    ("npm_install_log", npm_install_log, "Bash"),
    ("pytest_output", pytest_output, "Bash"),
    ("access_log", access_log, "Bash"),
    ("app_log", app_log, "Bash"),
    ("file_listing", file_listing, "Bash"),
    ("minified_js", minified_js, "Bash"),
    ("base64_json", base64_json, "mcp"),
    ("git_log_output", git_log_output, "Bash"),
    ("csv_export", csv_export, "Bash"),
    ("docker_build", docker_build, "Bash"),
]

# Each scenario: list of (tool_name, command, output) calls in ONE session.
SCENARIOS = {
    "pytest_rerun": [
        ("Bash", "python -m pytest", pytest_output(seed=505)),
        ("Bash", "python -m pytest", pytest_output(seed=515, fixed=True)),
        ("Bash", "python -m pytest", pytest_output(seed=525, fixed=True)),
    ],
    "kubectl_poll": [
        ("Bash", "kubectl get pods -A -o json", kubectl_pods_json(seed=303, phase_flip=9)),
        ("Bash", "kubectl get pods -A -o json", kubectl_pods_json(seed=303, phase_flip=9)),
        ("Bash", "kubectl get pods -A -o json", kubectl_pods_json(seed=303, phase_flip=-1)),
    ],
    "identical_rerun": [
        ("Bash", "find node_modules -type f", file_listing()),
        ("Bash", "find node_modules -type f", file_listing()),
    ],
}

# Output far beyond what the harness inlines: the hook only ever sees the
# read-back window, and without ctxslim the model gets a short preview.
OVERSIZE = [
    ("oversize_app_log", lambda: app_log(4500), "Bash"),
    ("oversize_json", lambda: pretty_api_json(400), "Bash"),
]
