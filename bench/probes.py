"""Fidelity probes: facts a correct answer about each output would need.

Token counts say how cheap a digest is; they say nothing about whether it
still answers questions. Each probe is a tuple of substrings taken from the
*source* output (never from a digest format) that must all survive in what
reaches the model: error messages, file names, section headings, record ids,
summary lines, the one unhealthy item in a list.

Retention = probes satisfied / probes total. It is a proxy for answerability,
not a proof — but it is reproducible, format-neutral, and is applied
identically to every version being compared.
"""

import json
import os
import re


def _first_last(lines):
    lines = [ln for ln in lines if ln.strip()]
    return [(lines[0],), (lines[-1],)]


def pretty_api_json(text):
    users = json.loads(text)["users"]
    return ([(k,) for k in users[0]]
            + [(str(users[0]["id"]),), (users[0]["username"],),
               (str(users[-1]["id"]),), (users[-1]["username"],),
               ("active",), ("pending",), ("suspended",)])


def compact_api_json(text):
    doc = json.loads(text)
    ev = doc["events"]
    return ([(k,) for k in ev[0]]
            + [(ev[0]["event_id"],), (ev[-1]["event_id"],), (doc["next_cursor"],),
               ("pull_request",), ("issue_comment",)])


def _pods(text):
    return json.loads(text)["items"]


def kubectl_pods_json(text):
    pods = _pods(text)
    return [(pods[0]["metadata"]["name"],), (pods[-1]["metadata"]["name"],),
            ("Running",), ("prod",), ("staging",), ("default",),
            ("containerStatuses",), ("restartCount",), ("nodeName",)]


def npm_install_log(text):
    dep = re.findall(r"npm warn deprecated (\S+):", text)
    return [(d,) for d in dep] + [("added 1284 packages",),
                                  ("3 vulnerabilities (2 moderate, 1 high)",),
                                  ("npm audit fix",)]


def pytest_output(text):
    failed = re.findall(r"^FAILED (\S+)", text, re.M)
    asserts = re.findall(r"^E\s+(AssertionError: assert \d+ == \d+)", text, re.M)
    summary = re.findall(r"(\d+ failed, \d+ passed)", text)
    return [(f,) for f in failed] + [(a,) for a in asserts] + [(s,) for s in summary]


def access_log(text):
    lines = text.splitlines()
    endpoints = sorted(set(re.findall(r'"GET (\S+) HTTP', text)))
    statuses = [(f'" {code} ',) for code in ("500", "404") if f'" {code} ' in text]
    return ([(e,) for e in endpoints] + statuses
            + [(lines[0].split()[0],), (lines[-1].split()[0],)])


def app_log(text):
    return [("starting ingest batch 4411",), ("ERROR connection reset by peer",),
            ("psycopg2.OperationalError: server closed the connection unexpectedly",),
            ('File "/app/ingest/worker.py", line 214, in flush',),
            ("Traceback (most recent call last)",), ("shutting down",),
            ("heartbeat ok",), ("processed record",)]


def _path_probe(path):
    d, b = os.path.split(path)
    return (d + "/", b)


def file_listing(text):
    lines = text.splitlines()
    pkgs = sorted({ln.split("/")[2] for ln in lines})
    return ([(f"node_modules/{p}/",) for p in pkgs]
            + [_path_probe(lines[0]), _path_probe(lines[-1])])


def minified_js(text):
    return [(text[:24],), (text[-12:],)]


def base64_json(text):
    doc = json.loads(text)
    out = [(doc["message_id"],), ("image/png",)]
    for att in doc["attachments"]:
        out += [(att["attachment_id"],), (att["filename"],)]
    return out


def git_log_output(text):
    return _first_last(text.splitlines())


def csv_export(text):
    lines = text.splitlines()
    return ([(c,) for c in lines[0].split(",")]
            + [(lines[1].split(",")[0],), (lines[-1].split(",")[0],),
               ("paid",), ("refunded",), ("pending",)])


def docker_build(text):
    return [("[base 1/4]",), ("[deps 1/4]",), ("[build 1/4]",), ("[runtime 1/4]",),
            ("#1 [internal] load build definition from Dockerfile",),
            ("#7 exporting to image",), ("#7 DONE 2.4s",)]


def source_code(text):
    top = re.findall(r"^(class \w+|def \w+\()", text, re.M)
    methods = re.findall(r"^    (def \w+\()", text, re.M)
    return ([("Order processing service.",)] + [(t,) for t in top]
            + [(m,) for m in methods[::7]])


def git_diff(text):
    paths = re.findall(r"^diff --git a/(\S+)", text, re.M)
    out = [("Move retry policy into the transport layer",)]
    out += [(p,) for p in paths]
    # the first changed line of the first, middle and last modified file
    blocks = text.split("\ndiff --git ")[1:]
    for block in (blocks[0], blocks[len(blocks) // 2], blocks[-2]):
        changed = [ln for ln in block.splitlines()[4:] if ln[:1] in "+-" and ln[:3] not in ("+++", "---")]
        if changed:
            out.append((changed[0],))
    return out


def grep_output(text):
    lines = text.splitlines()
    paths = []
    first = {}
    for ln in lines:
        path, _, rest = ln.split(":", 2)
        if path not in first:
            first[path] = rest.strip()
            paths.append(path)
    out = [(p,) for p in paths]
    out += [(p, first[p]) for p in paths[::9]]
    return out


def lint_output(text):
    paths = sorted(set(re.findall(r"^(\S+?):\d+:\d+: ", text, re.M)))
    codes = sorted(set(re.findall(r"^\S+?:\d+:\d+: (\w+) ", text, re.M)))
    found = re.findall(r"^Found \d+ errors\.$", text, re.M)
    return ([(p,) for p in paths] + [(c,) for c in codes]
            + [(f,) for f in found] + [("41 fixable",)])


def compiler_errors(text):
    paths = sorted(set(re.findall(r"^(\S+?)\(\d+,\d+\): ", text, re.M)))
    codes = sorted(set(re.findall(r"error (TS\d+):", text)))
    found = re.findall(r"^Found \d+ errors in \d+ files\.$", text, re.M)
    return ([(p,) for p in paths] + [(c,) for c in codes] + [(f,) for f in found]
            + [("Cannot find module '@app/legacy-auth'",)])


def markdown_doc(text):
    heads = re.findall(r"^## (.+)$", text, re.M)
    return ([("Ingestion Pipeline Runbook",)] + [(h,) for h in heads]
            + [("This runbook covers day-two operations",),
               ("Escalate to the storage team if recovery exceeds the four hour objective.",)])


def ndjson_logs(text):
    lines = text.splitlines()
    recs = [json.loads(ln) for ln in lines]
    errs = sorted({r["msg"] for r in recs if r["level"] == "error"})
    return ([(e,) for e in errs] + [("slow request",)]
            + [(k,) for k in recs[0]] + [(recs[0]["ts"],), (recs[-1]["ts"],)])


def ansi_progress(text):
    pkgs = re.findall(r"Downloading (\S+?)-cp311", text)
    return ([(p,) for p in pkgs]
            + [("Successfully installed",),
               ("WARNING: The script f2py is installed in '/home/ci/.local/bin' which is not on PATH.",)])


def midsize_json(text):
    doc = json.loads(text)
    return [(doc["environment"],)] + [(f["key"],) for f in doc["flags"]]


def paths_midsize(text):
    lines = text.splitlines()
    return [_path_probe(p) for p in lines[::8]]


# --- session scenarios: probes over everything the model saw in the session ---

def scenario_pytest_rerun(calls):
    first, last = calls[0], calls[-1]
    out = pytest_output(first)[:4]  # run 1 failures were seen in full
    out += [(f,) for f in re.findall(r"^FAILED (\S+)", last, re.M)]
    out += [(s,) for s in re.findall(r"(\d+ failed, \d+ passed)", last)]
    return out


def scenario_kubectl_poll(calls):
    pods = _pods(calls[0])
    crashing = [p for p in pods if p["status"]["phase"] != "Running"]
    out = [("CrashLoopBackOff",)] + [(p["metadata"]["name"],) for p in crashing]
    out += [(pods[0]["metadata"]["name"],), ("Running",)]
    return out


def scenario_identical_rerun(calls):
    return file_listing(calls[0])


PROBES = {name: fn for name, fn in globals().items()
          if callable(fn) and not name.startswith("_") and name not in ("json", "os", "re")}


def retention(name: str, source, injected: str) -> tuple[int, int]:
    """(satisfied, total) probes for a sample or scenario."""
    fn = PROBES.get(name.replace("scenario:", "scenario_"))
    if fn is None:
        return (0, 0)
    probes = fn(source)
    hit = sum(1 for parts in probes if all(part in injected for part in parts))
    return (hit, len(probes))
