"""Unified diffs (`git diff`, `git show`, `git log -p`, `diff -u`).

A head/tail window of a diff shows the first file and the last hunk and hides
that anything else changed. The digest instead keeps the shape of the whole
change:

- the commit header and message,
- a table of EVERY file: +/− counts, hunk count, and its line range in the
  stored output (so `slim lines <id> A-B` returns exactly that file's diff),
- as much of each hunk as the budget allows, spread evenly across hunks, with
  an explicit count of what each hunk still holds.

Hunks are parsed by their declared line counts, so a removed line that happens
to start with `-- ` is never mistaken for a file header.
"""

import re
from dataclasses import dataclass, field

from .common import clip

_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
_GIT = re.compile(r"^diff --git a/(.+?) b/(.+)$")
_COMMIT = re.compile(r"^commit ([0-9a-f]{7,40})\b")
_META = ("index ", "new file mode", "deleted file mode", "similarity index",
         "rename from ", "rename to ", "old mode", "new mode", "Binary files ",
         "copy from ", "copy to ", "dissimilarity index")

MAX_PREAMBLE_LINES = 14
MAX_HUNK_LINES = 14
MAX_FILES_LISTED = 150
MAX_BODY_LINE = 240


@dataclass
class _Hunk:
    header: str
    start: int
    lines: list = field(default_factory=list)
    adds: int = 0
    dels: int = 0


@dataclass
class _File:
    path: str
    start: int
    end: int = 0
    flags: list = field(default_factory=list)
    hunks: list = field(default_factory=list)
    commit: str = ""

    @property
    def adds(self):
        return sum(h.adds for h in self.hunks)

    @property
    def dels(self):
        return sum(h.dels for h in self.hunks)


def looks_like_diff(lines: list[str]) -> bool:
    if not any(ln.startswith("@@ ") and _HUNK.match(ln) for ln in lines):
        return False
    first = next(
        (i for i, ln in enumerate(lines) if ln.startswith(("diff --git ", "--- ", "@@ "))), None
    )
    if first is None or not any(ln.startswith(("diff --git ", "+++ ")) for ln in lines):
        return False
    body = lines[first:]
    diffy = sum(
        1 for ln in body
        if not ln or ln[0] in " +-@\\" or ln.startswith(("diff ", "commit ", "Author:", "Date:", "Merge:") + _META)
    )
    return diffy >= 0.9 * len(body) and len(body) >= 0.5 * len(lines)


def _parse(lines: list[str]):
    preamble: list[str] = []
    files: list[_File] = []
    commits: dict[str, str] = {}  # sha -> subject
    cur: _File | None = None
    hunk: _Hunk | None = None
    old_left = new_left = 0
    commit = ""
    want_subject = False

    for no, ln in enumerate(lines, 1):
        # Inside a hunk a line is body iff it starts with ' ', '+', '-' or '\\'.
        # Declared counts only settle the one ambiguity (a '--- '/'+++ ' line),
        # so a wrong count or a truncated diff can never swallow the next file.
        tag = ln[:1]
        open_counts = old_left > 0 or new_left > 0
        if hunk is None:
            in_body = False
        elif tag == "":
            in_body = open_counts  # a blank context line whose space was stripped
        elif tag in (" ", "+", "-", "\\"):
            # once the declared counts are used up, a file header or a mail
            # signature ("-- ") is not part of the hunk
            in_body = open_counts or not (ln.startswith(("--- ", "+++ ")) or ln.rstrip() == "--")
        else:
            in_body = False
        if in_body:
            if tag == "+":
                new_left -= 1
                hunk.adds += 1
            elif tag == "-":
                old_left -= 1
                hunk.dels += 1
            elif tag != "\\":  # context (a stripped blank context line is "")
                old_left -= 1
                new_left -= 1
            hunk.lines.append(ln)
            cur.end = no
            continue
        hunk = None
        m = _COMMIT.match(ln)
        if m:
            commit = m.group(1)[:12]
            commits[commit] = ""
            want_subject = True
            cur = None
            if not files:
                preamble.append(ln)
            continue
        if ln.startswith("diff --git "):
            g = _GIT.match(ln)
            cur = _File(g.group(2) if g else ln[11:], no, no, commit=commit)
            files.append(cur)
            continue
        if ln.startswith("--- ") and (cur is None or cur.hunks):
            cur = _File(ln[4:].split("\t")[0], no, no, commit=commit)  # plain `diff -u`
            files.append(cur)
            continue
        if cur is not None:
            cur.end = no
            if ln.startswith("+++ "):
                target = ln[4:].split("\t")[0]
                if target != "/dev/null":
                    cur.path = target[2:] if target.startswith("b/") else target
                continue
            if ln.startswith("--- "):
                continue
            if ln.startswith("new file mode"):
                cur.flags.append("new")
            elif ln.startswith("deleted file mode"):
                cur.flags.append("deleted")
            elif ln.startswith("rename from "):
                cur.flags.append(f"renamed from {ln[12:]}")
            elif ln.startswith("Binary files "):
                cur.flags.append("binary")
            h = _HUNK.match(ln)
            if h:
                hunk = _Hunk(ln, no)
                old_left = int(h.group(1)) if h.group(1) is not None else 1
                new_left = int(h.group(2)) if h.group(2) is not None else 1
                cur.hunks.append(hunk)
            continue
        # text between commits / before the first file
        if want_subject and ln.startswith("    ") and ln.strip():
            commits[commit] = ln.strip()
            want_subject = False
        if not files:
            preamble.append(ln)
    return preamble, files, commits


def compress_diff(lines: list[str], budget: int) -> str:
    preamble, files, commits = _parse(lines)
    while preamble and not preamble[-1].strip():
        preamble.pop()
    out = [clip(ln, MAX_BODY_LINE) for ln in preamble[:MAX_PREAMBLE_LINES]]
    if len(preamble) > MAX_PREAMBLE_LINES:
        out.append(f"[… {len(preamble) - MAX_PREAMBLE_LINES} more message lines …]")

    adds, dels = sum(f.adds for f in files), sum(f.dels for f in files)
    out.append(
        f"[diff: {len(files)} files, +{adds} −{dels}; every file listed with its line "
        f"range in the full output; hunks below show changed lines only (context omitted)]"
    )
    listed = files[:MAX_FILES_LISTED]
    last_commit = files[0].commit if files else ""
    multi = len(commits) > 1
    for f in listed:
        if multi and f.commit != last_commit or (multi and f is listed[0]):
            out.append(f"commit {f.commit} {commits.get(f.commit, '')}".rstrip())
            last_commit = f.commit
        flags = f" [{', '.join(f.flags)}]" if f.flags else ""
        out.append(
            f"{f.path}  +{f.adds} −{f.dels}  {len(f.hunks)} hunk{'s' * (len(f.hunks) != 1)}"
            f"  lines {f.start}–{f.end}{flags}"
        )
    if len(files) > len(listed):
        rest = files[len(listed):]
        out.append(f"[… {len(rest)} more files, +{sum(f.adds for f in rest)} "
                   f"−{sum(f.dels for f in rest)} …]")

    # Hunk bodies: changed lines only. Context is unchanged code — the hunk
    # header already says where — so the budget goes to what actually changed.
    # Hunks are taken round-robin across files (first hunk of every file, then
    # second, …) and shown whole (up to a cap), so each file gets a real sample
    # instead of the budget draining into the first file or into bare headers.
    remaining = budget - sum(len(x) + 1 for x in out) - 60
    chosen: dict[int, list] = {}  # id(hunk) -> rendered lines
    opened: set[int] = set()
    misses = 0
    depth = 0
    total_hunks = sum(len(f.hunks) for f in listed)
    while misses < 6 and depth < max((len(f.hunks) for f in listed), default=0):
        for f in listed:
            if depth >= len(f.hunks) or misses >= 6:
                continue
            h = f.hunks[depth]
            changed = [ln for ln in h.lines if ln[:1] in ("+", "-")]
            block = [clip(h.header, MAX_BODY_LINE)]
            block += [clip(ln, MAX_BODY_LINE) for ln in changed[:MAX_HUNK_LINES]]
            if len(changed) > MAX_HUNK_LINES:
                rest = changed[MAX_HUNK_LINES:]
                block.append(f"[… +{sum(1 for ln in rest if ln[:1] == '+')} "
                             f"−{sum(1 for ln in rest if ln[:1] == '-')} more in this hunk …]")
            cost = sum(len(x) + 1 for x in block) + (0 if id(f) in opened else len(f.path) + 4)
            if cost > remaining:
                misses += 1
                continue
            remaining -= cost
            opened.add(id(f))
            chosen[id(h)] = block
        depth += 1
    for f in listed:
        blocks = [chosen[id(h)] for h in f.hunks if id(h) in chosen]
        if blocks:
            out.append(f"== {f.path}")
            for block in blocks:
                out.extend(block)
    if len(chosen) < total_hunks:
        out.append(f"[changes shown for {len(chosen)} of {total_hunks} hunks; "
                   f"the file table gives each file's line range]")
    return "\n".join(out)
