"""Line-oriented text that is neither a log nor structured data.

- File contents (code, markdown, config): head + tail plus an *outline* of the
  omitted middle — definitions / headings / sections with their line numbers —
  so the reader can see what the file contains and fetch exactly the part it
  needs with `slim lines <id> A-B`. Error-ish words are ordinary vocabulary in
  source code, so no "important line" picking happens here.
- Command output of unknown shape: head/tail window plus error/warning lines
  (with their indented continuation), bounded and explicitly counted when cut.
- Delimited tables (CSV/TSV): header, first/last rows, notable rows and a
  profile of every column.
- Structureless blobs (minified bundles, encoded dumps): a short prefix/suffix.

Every omission marker carries the omitted line range.
"""

import re
from collections import Counter

from . import jsonlike
from .common import IMPORTANT, clip, omitted

HEAD_CHARS = 2600
TAIL_CHARS = 1200
BLOB_HEAD_CHARS = 800
BLOB_TAIL_CHARS = 200
BLOB_AVG_LINE = 2000
CONTEXT_AFTER_IMPORTANT = 6
IMPORTANT_PER_TEMPLATE = 3

_HEX = re.compile(r"0x[0-9a-fA-F]+|[0-9a-fA-F]{8,}")
# digit runs are wildcards, except an HTTP status code: `" 404 ` is a category
_NUM = re.compile(r"(?<=HTTP/\d\.\d\" )(\d{3})\b|\d+")

_CODE_EXT = {"py", "pyi", "js", "jsx", "mjs", "cjs", "ts", "tsx", "go", "rs", "java", "kt",
             "c", "h", "cc", "cpp", "hpp", "cs", "rb", "php", "swift", "scala", "sh", "bash",
             "zsh", "lua", "pl", "r", "sql", "css", "scss", "html", "vue", "svelte", "tf",
             "dart", "ex", "exs", "clj", "hs", "m", "mm", "proto", "gradle"}
_DOC_EXT = {"md", "mdx", "rst", "adoc"}  # not "txt": as often a saved log as a document
_CONFIG_EXT = {"yaml", "yml", "toml", "ini", "cfg", "conf", "env", "properties"}
_LOG_EXT = {"log", "out", "err"}
_FILE_CMD = re.compile(r"^\s*(?:cat|bat|head|tail|sed|nl|less|more)\b[^|;&<>]*?[\w./~-]*\.(\w{1,10})\s*$")
_FILE_ARG = re.compile(r"^file:.*\.(\w{1,10})$")

# top-level definitions/imports: evidence that text is source code
_TOP_CODE = re.compile(
    r"^(?:(?:async )?def \w|class \w|import \w|from \S+ import |(?:export |async )*function\b|"
    r"export (?:default |const |class |type |interface )|(?:const|let|var) \w+ = |func [\w(]|"
    r"(?:pub(?:\([a-z]+\))? )?(?:async )?fn \w|impl[ <]|(?:pub )?(?:struct|enum|trait|mod) \w|"
    r"package [\w.]+;?$|use [\w:]+|using [\w.]+;|namespace \w|#include [<\"]|#define \w|"
    r"(?:public|private|protected|internal|static|abstract|final) [\w<>\[\], ]+[({]?)"
)
# outline entries inside code (any indentation)
_DEF = re.compile(
    r"^\s*(?:(?:async\s+)?def\s+\w+|class\s+\w+|(?:export\s+)?(?:default\s+)?(?:async\s+)?function\b\s*\*?\s*\w*|"
    r"(?:export\s+)?(?:abstract\s+)?class\s+\w+|(?:export\s+)?(?:interface|type|enum)\s+\w+|"
    r"(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn|struct|enum|trait|mod)\s+\w+|impl\b[^;]*$|func\s+[\w(]|"
    r"(?:public|private|protected|internal|static)\b[^=;]*\(|"
    r"(?:export\s+)?(?:const|let|var)\s+\w+\s*=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>)"
)
_HEADING = re.compile(r"^#{1,6}\s+\S")
# what a real markdown document has besides top-level "# " lines (which shell
# scripts also print as banners): sub-headings, list items, fences, links
_MD_FEATURE = re.compile(r"^(?:#{2,6}\s+\S|\s*[-*+] \S|\s*\d+\. \S|```)|\[[^\]]+\]\([^)]+\)")
_NUMBERISH = re.compile(r"^[-+]?\d[\d.,:/\-]*$")
_SECTION = re.compile(r"^(?:\[[^\]]+\]\s*$|[\w.\"'-][^:=#]*[:=]\s*(?:[|>]-?)?\s*$)")
_NOT_A_SECTION = re.compile(r"^(?:[})\]]|else\b|try\b|finally\b|except\b|#|//|/\*|\*|\"\"\"|''')")


def hint_kind(hint: str) -> str | None:
    """What a command (or a tool's file argument) says about the content."""
    if not hint:
        return None
    m = _FILE_CMD.match(hint) or _FILE_ARG.match(hint)
    if not m:
        return None
    ext = m.group(1).lower()
    for kind, exts in (("code", _CODE_EXT), ("markdown", _DOC_EXT),
                       ("config", _CONFIG_EXT), ("log", _LOG_EXT)):
        if ext in exts:
            return kind
    return None


def sniff_file_kind(lines: list[str]) -> str | None:
    """Conservative content check: only clear-cut source code or markdown.
    Anything doubtful stays 'command output', which keeps error lines."""
    content = [ln for ln in lines if ln.strip()]
    if len(content) < 20:
        return None
    n = len(content)
    top = sum(1 for ln in content if _TOP_CODE.match(ln))
    defs = sum(1 for ln in content if _DEF.match(ln))
    indented = sum(1 for ln in content if ln[:1] in " \t")
    # Column-0 definitions/imports are what separates a source file from
    # output that merely quotes code (tracebacks, pytest failure blocks).
    if top >= 3 and top + defs >= max(8, 0.03 * n) and indented >= 0.3 * n:
        return "code"
    in_fence = False
    headings = 0
    for ln in lines:
        if ln.startswith("```"):
            in_fence = not in_fence
        elif not in_fence and _HEADING.match(ln):
            headings += 1
    if headings >= 3 and headings >= 0.01 * n and top < 3:
        if sum(1 for ln in content if _MD_FEATURE.search(ln)) >= 3:
            return "markdown"
    return None


# --- file contents: head + outline + tail --------------------------------------

def _outline(lines: list[str], kind: str) -> list[tuple[int, int, str]]:
    """(line_no, indent, text) for structural lines."""
    out = []
    in_fence = False
    for i, ln in enumerate(lines):
        if kind == "markdown":
            if ln.startswith("```"):
                in_fence = not in_fence
            elif not in_fence and _HEADING.match(ln):
                out.append((i + 1, len(ln) - len(ln.lstrip("#")), ln.strip()))
            continue
        stripped = ln.strip()
        if len(stripped) < 4:
            continue
        indent = len(ln) - len(ln.lstrip())
        if kind == "code" and _DEF.match(ln):
            out.append((i + 1, indent, stripped))
        elif indent == 0 and not _NOT_A_SECTION.match(ln):
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            opens_block = nxt[:1] in " \t" and nxt.strip() != ""
            if (kind == "config" and _SECTION.match(ln)) or (kind == "code" and opens_block and len(stripped) >= 6):
                out.append((i + 1, 0, stripped))
    return out


def _pick_outline(entries: list, cap: int) -> list:
    """At most `cap` entries: whole indentation levels from the shallowest
    down while they fit; a level that does not fit is sampled evenly, so the
    outline still spans the entire file rather than stopping part-way."""
    if len(entries) <= cap:
        return entries
    chosen: list = []
    for depth in sorted({e[1] for e in entries}):
        level = [e for e in entries if e[1] == depth]
        room = cap - len(chosen)
        if len(level) <= room:
            chosen += level
            continue
        if room > 1:
            step = (len(level) - 1) / (room - 1)
            chosen += [level[round(k * step)] for k in range(room)]
        break
    return sorted(set(chosen))


def compress_outline(lines: list[str], budget: int, kind: str, keep_errors: bool = False) -> str:
    """`keep_errors`: the kind was guessed from the content rather than given
    by a file name, so this may still be command output — error/warning lines
    in the omitted part are listed too, and counted when they do not fit."""
    n = len(lines)
    entries = _outline(lines, kind)
    body = ""
    for head, tail, cap, limit, err_cap in ((40, 10, 90, 200, 12), (28, 8, 70, 160, 10),
                                            (18, 6, 50, 140, 8), (10, 4, 35, 120, 6),
                                            (6, 2, 20, 100, 4)):
        head, tail = min(head, n), min(tail, max(0, n - head))
        middle = [e for e in entries if head < e[0] <= n - tail]
        chosen = _pick_outline(middle, cap)
        errors, hidden = [], 0
        if keep_errors:
            window = set(range(head)) | set(range(n - tail, n))
            picked, total = select_important(lines, window, err_cap)
            errors = [(i + 1, len(lines[i]) - len(lines[i].lstrip()), lines[i].strip()) for i in picked]
            hidden = total - sum(1 for i in picked if IMPORTANT.search(lines[i]))
        out = [clip(ln, limit) for ln in lines[:head]]
        if n - tail > head:
            what = "headings" if kind == "markdown" else "definitions/sections"
            listed = sorted(set(chosen) | set(errors))
            label = f"{what} and error lines" if errors else what
            note = f"{label} inside, as `line: text`" if listed else ""
            out.append(omitted(head + 1, n - tail, note))
            out.extend(f"  {no}: {' ' * min(indent, 8)}{clip(text, limit)}" for no, indent, text in listed)
            if len(chosen) < len(middle):
                out.append(f"  [+{len(middle) - len(chosen)} more {what} not listed]")
            if hidden:
                out.append(f"  [+{hidden} more error/warning line{'s' * (hidden != 1)} not shown]")
        out.extend(clip(ln, limit) for ln in lines[n - tail:] if tail)
        body = "\n".join(out)
        if len(body) <= budget:
            break
    return body


# --- command output of unknown shape: window + error lines ----------------------

def _template(line: str) -> str:
    return _NUM.sub(lambda m: m.group(1) or "#", _HEX.sub("#x", line))


def select_important(lines: list[str], skip: set, cap: int) -> tuple[list[int], int]:
    """Indices of error/warning lines (plus indented continuation) to keep
    outside `skip`, and how many matching lines exist in total. Repeats of one
    pattern are limited; if still over the cap, the first three quarters and
    the last quarter are kept — the final errors usually carry the verdict."""
    hits = [i for i, ln in enumerate(lines) if i not in skip and IMPORTANT.search(ln)]
    total = len(hits)
    per_template: Counter = Counter()
    limited = []
    for i in hits:
        tpl = _template(lines[i])
        per_template[tpl] += 1
        if per_template[tpl] <= IMPORTANT_PER_TEMPLATE:
            limited.append(i)
    if len(limited) > cap:
        lead = cap * 3 // 4
        limited = limited[:lead] + limited[len(limited) - (cap - lead):]
    keep = []
    for i in limited:
        keep.append(i)
        for j in range(i + 1, min(i + 1 + CONTEXT_AFTER_IMPORTANT, len(lines))):
            ln = lines[j]
            if ln[:1] not in " \t" or not ln.strip() or IMPORTANT.search(ln):
                break
            if j not in skip:
                keep.append(j)
    return keep, total


def render_kept(lines: list[str], keep: list[int], limit: int, hidden_important: set = frozenset()) -> list[str]:
    """Kept lines in order, with line-ranged omission markers between them."""
    out = []
    prev = -1
    for i in sorted(set(keep)) + [len(lines)]:
        if i != prev + 1:
            lost = sum(1 for j in hidden_important if prev < j < i)
            note = f"incl. {lost} more error/warning line{'s' * (lost != 1)}" if lost else ""
            out.append(omitted(prev + 2, i, note))
        if i < len(lines):
            out.append(clip(lines[i], limit))
        prev = i
    return out


def compress_window(lines: list[str], budget: int, important: bool = True) -> str:
    n = len(lines)
    avg = sum(len(ln) for ln in lines) / max(1, n)
    limit = 500 if avg > 200 else 240
    per_line = min(avg, limit) + 1
    room = max(8, int(budget / per_line))
    head, tail, cap = min(40, int(room * 0.6)), min(20, int(room * 0.3)), 60 if important else 0
    all_important = {i for i, ln in enumerate(lines) if IMPORTANT.search(ln)} if important else set()
    body = ""
    for _ in range(7):
        head, tail = max(3, min(head, n)), max(2, min(tail, max(0, n - head)))
        window = set(range(head)) | set(range(n - tail, n))
        extra, _ = select_important(lines, window, cap) if cap else ([], 0)
        keep = sorted(window | set(extra))
        hidden = all_important - set(keep)
        body = "\n".join(render_kept(lines, keep, limit, hidden))
        if len(body) <= budget:
            break
        head, tail, cap, limit = head * 3 // 4, tail * 3 // 4, cap * 2 // 3, max(120, limit * 3 // 4)
    return body


# --- structureless blobs ---------------------------------------------------------

def compress_chars(text: str, n_lines: int, budget: int) -> str:
    """Few lines but huge content: char-based elision."""
    if len(text) / max(1, n_lines) >= BLOB_AVG_LINE:
        head, tail = BLOB_HEAD_CHARS, BLOB_TAIL_CHARS
    else:
        head, tail = HEAD_CHARS, TAIL_CHARS
    scale = min(1.0, budget / (head + tail + 40))
    head, tail = int(head * scale), int(tail * scale)
    dropped = len(text) - head - tail
    return text[:head] + f"\n[… {dropped:,} chars omitted …]\n" + text[len(text) - tail:]


# --- delimited tables --------------------------------------------------------------

def parse_delimited(lines: list[str]) -> str | None:
    content = [ln for ln in lines if ln.strip()]
    if len(content) < 20:
        return None
    sample = content[:: max(1, len(content) // 60)]
    header = content[0]
    header_tpl = _template(header)
    for delim in (",", "\t", "|", ";"):
        cols = header.count(delim)
        if cols < 2 or sum(1 for ln in sample if ln.count(delim) == cols) < 0.95 * len(sample):
            continue
        # Lines with a regular comma count are not yet a table ("step 3, loss
        # 0.2, lr 0.001"). A header names its columns: no bare numbers, and it
        # does not look like the rows beneath it.
        if any(_NUMBERISH.match(c.strip()) for c in header.split(delim)):
            continue
        if sum(1 for ln in sample[1:] if _template(ln) == header_tpl) > 0.05 * len(sample):
            continue
        if delim == "," and sum(1 for ln in sample if ", " in ln) > 0.5 * len(sample):
            continue
        return delim
    return None


def _typed(cell: str):
    cell = cell.strip()
    try:
        return int(cell)
    except ValueError:
        try:
            return float(cell)
        except ValueError:
            return cell


def compress_delimited(lines: list[str], delim: str, budget: int) -> str:
    n = len(lines)
    first = next(i for i, ln in enumerate(lines) if ln.strip())  # the header line
    header = []
    for k, h in enumerate(lines[first].split(delim)):
        name = h.strip() or f"col{k + 1}"
        header.append(name if name not in header else f"{name}#{k + 1}")
    rows, row_lines, stray = [], [], []
    for i in range(first + 1, n):
        ln = lines[i]
        if not ln.strip():
            continue
        cells = ln.split(delim)
        if len(cells) == len(header):
            rows.append({h: _typed(c) for h, c in zip(header, cells)})
            row_lines.append(i)
        else:
            stray.append(i)
    # a line that does not fit the columns is not a row — it may be the error
    stray_errors = [i for i in stray if IMPORTANT.search(lines[i])]
    name = {",": "comma", "\t": "tab", "|": "pipe", ";": "semicolon"}[delim]
    body = ""
    for head, tail, cap, limit in ((8, 3, 10, 300), (5, 2, 6, 200), (3, 1, 3, 160), (2, 1, 1, 120)):
        window = set(range(min(first + head + 1, n))) | set(range(max(0, n - tail), n))
        base = {k for k, i in enumerate(row_lines) if i in window}
        notable = [row_lines[k] for k in jsonlike._notable_rows(rows, base, cap)]
        errors = [i for i in stray_errors if i not in window][:cap]
        keep = sorted(window | set(notable) | set(errors))
        out = [f"{name}-delimited table: {len(rows)} rows × {len(header)} cols; header, first {head}, "
               f"last {tail}" + (f", {len(notable)} notable rows" if notable else "")
               + (f"; {len(stray)} lines do not fit the columns" if stray else "")]
        out += render_kept(lines, keep, limit, set(stray_errors) - set(keep))
        out += jsonlike._profile(rows, len(rows))
        body = "\n".join(out)
        if len(body) <= budget:
            break
    return body
