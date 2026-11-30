"""Search results, diagnostics and path listings: factor out the repetition.

`grep -n`, `rg`, linters and compilers print `path:line: text` — the path is
repeated on every line and often outweighs the payload. File listings repeat
every directory prefix. Stating each path/directory once is a lossless
re-encoding; when the regrouped form fits the budget nothing is omitted.

When it does not fit, every file (or directory) is still listed with its
count, matches are shown evenly across files up to the budget, and
diagnostics get a per-code summary with one example each — so the one
`Cannot find module` among two hundred type errors is never dropped.
"""

import os
import re
from collections import Counter

from .common import IMPORTANT, clip

# path:line[:col]: text   (grep -n, rg, ruff, mypy, gcc/clang, go vet, eslint unix)
_COLON = re.compile(r"^((?:[A-Za-z]:[\\/])?[^:\s]{1,300}?):(\d+):(?:(\d+):)?(.*)$")
# path(line,col): text    (tsc, msbuild)
_PAREN = re.compile(r"^([^\s(]{1,300}?)\((\d+)(?:,(\d+))?\):\s?(.*)$")
_PATHISH = re.compile(r"[/\\]|\.\w{1,8}$")
_NUMERIC = re.compile(r"^[\d.]+$")
_CODE = re.compile(r"\b(?:error|warning|note)\b[ :]*\s*([A-Z]{1,5}\d{2,5})\b|^\s*([A-Z]{1,5}\d{2,5})\b")
_SEVERITY = re.compile(r"\b(error|warning|note|info)\b", re.IGNORECASE)
_PATH_LINE = re.compile(r"^(?:\.{0,2}/|~/)?[^\s/:*?\"<>|]+(?:/[^\s/:*?\"<>|]+)*/?$")

MIN_MATCHES = 12
MIN_PATHS = 30
MAX_FILES_LISTED = 200
MAX_DIRS_LISTED = 150
MAX_MATCH_CHARS = 200


def _parse(line: str):
    m = _COLON.match(line) or _PAREN.match(line)
    if not m or not _PATHISH.search(m.group(1)) or _NUMERIC.match(m.group(1)):
        return None  # "10.0.0.5:8080: msg" is a host, not a file
    return m.group(1), m.group(2), m.group(3), m.group(4)


def parse_matches(lines: list[str]):
    """(matches, other_lines) if this is grep/diagnostic-style output."""
    content = [ln for ln in lines if ln.strip()]
    if len(content) < MIN_MATCHES:
        return None
    # cheap reject on a sample before parsing everything
    probe = content[:: max(1, len(content) // 40)]
    if sum(1 for ln in probe if _parse(ln)) < 0.6 * len(probe):
        return None
    matches, other = [], []
    for no, ln in enumerate(lines, 1):
        if not ln.strip():
            continue
        parsed = _parse(ln)
        if parsed:
            matches.append(parsed)
        else:
            other.append((no, ln))
    if len(matches) < MIN_MATCHES or len(matches) < 0.7 * len(content):
        return None
    return matches, other


def compress_matches(parsed, budget: int, full: int | None = None) -> tuple[str, bool]:
    matches, other = parsed
    files: dict[str, list] = {}
    for path, line, col, text in matches:
        files.setdefault(path, []).append((line, col, text))

    def entry(line, col, text, limit=None):
        where = f"{line}:{col}" if col else line
        text = text if limit is None else clip(text, limit)
        return f"  {where}:{text}"

    def stray(limit=None):
        if not other:
            return []
        if limit is None:  # lossless tier: verbatim
            return ["other lines:"] + [f"  {ln}" for _, ln in other]
        shown = other[:2] + other[-limit:] if len(other) > limit + 2 else other
        out = ["other lines:"] + [f"  {clip(ln, 300)}" for _, ln in shown]
        if len(shown) < len(other):
            out.insert(1, f"  [{len(other) - len(shown)} of {len(other)} not shown]")
        return out

    head = f"{len(matches)} matches in {len(files)} files — grouped by file (path once, then line[:col]:text)"

    # tier 1: lossless regrouping
    everything = [head]
    for path, items in files.items():
        everything.append(f"{path} ({len(items)})")
        everything.extend(entry(*it) for it in items)
    everything += stray()
    body = "\n".join(everything)
    if len(body) <= (full or budget):
        return body, True

    # tier 2: every file with its count; matches spread evenly within the budget
    summary = _diagnostic_summary(matches)
    listed = list(files.items())[:MAX_FILES_LISTED]
    fixed = [head] + summary + stray(limit=5)
    fixed_len = sum(len(x) + 1 for x in fixed) + sum(len(p) + 24 for p, _ in listed)
    per_file = _fit_per_group(
        [[len(entry(*it, limit=MAX_MATCH_CHARS)) + 1 for it in items] for _, items in listed],
        budget - fixed_len,
    )
    out = [head] + summary
    for (path, items), k in zip(listed, per_file):
        out.append(f"{path} ({len(items)})")
        out.extend(entry(*it, limit=MAX_MATCH_CHARS) for it in items[:k])
        if k and k < len(items):
            out.append(f"  [+{len(items) - k} more]")
    if len(files) > len(listed):
        rest = list(files.items())[len(listed):]
        out.append(f"[… {len(rest)} more files, {sum(len(i) for _, i in rest)} matches …]")
    out += stray(limit=5)
    return "\n".join(out), False


def _diagnostic_summary(matches) -> list[str]:
    """Per-code (or per-severity) counts with one example each."""
    codes: Counter = Counter()
    example: dict[str, str] = {}
    severities: Counter = Counter()
    for _, _, _, text in matches:
        sev = _SEVERITY.search(text[:40])
        if sev:
            severities[sev.group(1).lower()] += 1
        m = _CODE.search(text[:60])
        if m:
            code = m.group(1) or m.group(2)
            codes[code] += 1
            example.setdefault(code, text.strip())
    out = []
    if severities:
        out.append("by severity: " + ", ".join(f"{s} ×{c}" for s, c in severities.most_common()))
    if codes and len(codes) <= 40 and sum(codes.values()) >= 0.5 * len(matches):
        out.append("by code (count, first example):")
        out.extend(f"  ×{c}\t{clip(example[code], 160)}" for code, c in codes.most_common())
    return out


def _fit_per_group(costs: list[list[int]], budget: int) -> list[int]:
    """How many leading items of each group to show: round-robin until the
    budget is spent, so no group is starved by an earlier large one."""
    shown = [0] * len(costs)
    remaining = budget
    progressed = True
    while progressed and remaining > 0:
        progressed = False
        for g, group in enumerate(costs):
            k = shown[g]
            if k < len(group) and group[k] <= remaining:
                remaining -= group[k]
                shown[g] = k + 1
                progressed = True
    return shown


# --- path listings -------------------------------------------------------------

MAX_OTHER_SHOWN = 8


def _other_lines(other: list[str]) -> list[str]:
    """Lines of a listing that are not paths — usually errors (`find: …:
    Permission denied`). Error-ish ones first; what does not fit is counted."""
    if not other:
        return []
    errors = [ln for ln in other if IMPORTANT.search(ln)]
    shown = errors[:MAX_OTHER_SHOWN]
    shown += [ln for ln in other if ln not in errors][: MAX_OTHER_SHOWN - len(shown)]
    out = [f"other lines ({len(other)}):"] + [f"  {clip(ln, 200)}" for ln in shown]
    if len(shown) < len(other):
        hidden_errors = len(errors) - len([ln for ln in shown if ln in errors])
        note = f", {hidden_errors} of them error/warning lines" if hidden_errors else ""
        out.append(f"  [{len(other) - len(shown)} more not shown{note}]")
    return out

def parse_paths(lines: list[str]):
    content = [ln for ln in lines if ln.strip()]
    if len(content) < MIN_PATHS:
        return None
    probe = content[:: max(1, len(content) // 40)]
    if sum(1 for ln in probe if "/" in ln and _PATH_LINE.match(ln)) < 0.9 * len(probe):
        return None
    good = [ln for ln in content if _PATH_LINE.match(ln)]
    if len(good) < 0.95 * len(content) or sum(1 for ln in good if "/" in ln) < 0.8 * len(good):
        return None
    return good, [ln for ln in content if not _PATH_LINE.match(ln)]


def compress_paths(parsed, budget: int, full: int | None = None) -> tuple[str, bool]:
    paths, other = parsed
    dirs: dict[str, list[str]] = {}
    for p in paths:
        if p.endswith("/"):
            dirs.setdefault(p, [])
            continue
        d, base = os.path.split(p)
        key = "./" if not d else d if d.endswith("/") else d + "/"
        dirs.setdefault(key, []).append(base)

    head = f"{len(paths)} paths in {len(dirs)} directories — grouped: dir/ (count): names"
    tail = _other_lines(other)

    everything = [head] + [f"{d} ({len(names)}): {' '.join(names)}" if names else d
                           for d, names in dirs.items()]
    if other:  # lossless tier: every one of them, verbatim
        everything += [f"other lines ({len(other)}):"] + [f"  {ln}" for ln in other]
    body = "\n".join(everything)
    if len(body) <= (full or budget):
        return body, True

    exts = Counter(os.path.splitext(p)[1] or "(none)" for p in paths if not p.endswith("/"))
    ext_line = "by extension: " + ", ".join(f"{e} ×{c}" for e, c in exts.most_common(12))
    listed = list(dirs.items())[:MAX_DIRS_LISTED]
    fixed_len = (len(head) + len(ext_line) + 2 + sum(len(t) + 1 for t in tail)
                 + sum(len(d) + 14 for d, _ in listed))
    per_dir = _fit_per_group([[len(n) + 1 for n in names] for _, names in listed],
                             budget - fixed_len)
    out = [head, ext_line]
    for (d, names), k in zip(listed, per_dir):
        more = f" …+{len(names) - k}" if k < len(names) else ""
        out.append(f"{d} ({len(names)}): {' '.join(names[:k])}{more}" if names else d)
    if len(dirs) > len(listed):
        rest = list(dirs.items())[len(listed):]
        out.append(f"[… {len(rest)} more directories, {sum(len(n) for _, n in rest)} paths …]")
    return "\n".join(out + tail), False
