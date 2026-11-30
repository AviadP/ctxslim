"""JSON and JSON-lines compression.

Tiers, cheapest loss first:

1. Lossless re-encoding. Compact separators (pretty-printing is tokens for
   zero information) and uniform arrays as tables — keys stated once. If the
   whole document fits the budget this way, nothing is omitted at all.
2. Sampled digest, tightened until it fits the budget. Arrays of records
   become tables even when records are nested (scalar leaves are flattened to
   dotted columns); what a sample cannot show is covered by:
     - a profile of ALL rows: value distributions, numeric ranges, constants;
     - notable rows: rows holding a rare value or an error-ish string are
       shown even when they sit in the elided middle — the one crashing pod
       in a list of forty is the row that matters.
   Long hex digests and base64 blobs are clipped to a recognizable prefix.
"""

import json
import re
from collections import Counter
from dataclasses import dataclass

from .common import IMPORTANT

MIN_TABLE_ROWS = 8
MAX_COLS = 16
MAX_PROFILE_PATHS = 28
RARE_COUNT = 2
DISTRIBUTION_MAX = 6

# 64+ hex chars is a digest (sha256 and up). Shorter runs — ObjectIds (24),
# MD5/UUIDs (32), git SHAs (40) — are identifiers the model has to be able to
# pass on verbatim, so they are never clipped.
_HEX_RE = re.compile(r"^(sha(?:256|512):)?([0-9a-fA-F]{64,})$")
_HEX_RUN_RE = re.compile(r"[0-9a-fA-F]{64,}")  # digests embedded in longer strings
_BLOB_RE = re.compile(r"^[A-Za-z0-9+/=_.:-]{200,}$")
_HEX_KEEP = 12
_BLOB_KEEP = 40
_LITERAL_LOOKALIKE = re.compile(r"^(?:true|false|null|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)$")
_DIGITS = re.compile(r"\d+")
_MISSING = object()


@dataclass(frozen=True)
class _Opts:
    lossless: bool = False
    table_head: int = 8
    table_tail: int = 3
    notable: int = 12
    sample_head: int = 5
    sample_tail: int = 2
    max_str: int = 400
    max_cell: int = 80
    max_keys: int = 40
    max_depth: int = 99
    example: int = 1200  # chars of the full example record under a nested table


_LEVELS = [
    _Opts(),
    _Opts(table_head=5, table_tail=2, notable=8, sample_head=3, sample_tail=1,
          max_str=200, max_cell=60, max_keys=30, example=800),
    _Opts(table_head=3, table_tail=1, notable=5, sample_head=2, sample_tail=1,
          max_str=100, max_cell=40, max_keys=20, max_depth=6, example=500),
    _Opts(table_head=2, table_tail=1, notable=3, sample_head=1, sample_tail=1,
          max_str=60, max_cell=30, max_keys=12, max_depth=4, example=0),
]


def compress_json(obj, budget: int, full: int | None = None) -> tuple[str, bool]:
    """Returns (digest, lossless). `full` bounds the lossless tier, `budget`
    the sampled tiers."""
    body = _render(obj, _Opts(lossless=True))
    if len(body) <= (full or budget):
        return body, True
    for opts in _LEVELS:
        body = _render(obj, opts)
        if len(body) <= budget:
            break
    return body, False


_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|[{}\[\],]')
_CLOSER = {"{": "}", "[": "]"}


def repair_truncated(text: str):
    """(object, chars_parsed) for a JSON document that was cut off mid-way —
    typically by an output size limit. The document is closed after its last
    complete element; the partial element at the cut is dropped."""
    from collections import deque

    stack: list[str] = []
    cuts: deque = deque(maxlen=6)  # (position, open containers) at recent commas
    for m in _TOKEN.finditer(text):
        tok = m.group()
        if tok in "{[":
            stack.append(tok)
        elif tok in "}]":
            if not stack:
                return None
            stack.pop()
        elif tok == "," and stack:
            cuts.append((m.start(), "".join(stack)))
    if not stack:
        return None  # balanced: not a truncation problem
    # Prefer the shallowest recent comma: it closes after a whole element
    # rather than leaving the last record with half its keys. A candidate
    # inside an unterminated string fails to parse and the next one is tried.
    for pos, open_containers in sorted(cuts, key=lambda c: (len(c[1]), -c[0])):
        candidate = text[:pos] + "".join(_CLOSER[c] for c in reversed(open_containers))
        try:
            return json.loads(candidate), pos
        except (json.JSONDecodeError, RecursionError):
            continue
    return None


def parse_ndjson(lines: list[str]):
    """[(line_no, record)] plus stray non-JSON lines, if this is JSON-lines."""
    content = [(i + 1, ln.strip()) for i, ln in enumerate(lines) if ln.strip()]
    if len(content) < MIN_TABLE_ROWS or content[0][1][:1] != "{":
        return None
    rows, stray = [], []
    allowed = len(content) // 10 + 1
    for no, s in content:
        if s[0] == "{" and s[-1] == "}":
            try:
                obj = json.loads(s)
            except (json.JSONDecodeError, RecursionError):
                obj = None
            if isinstance(obj, dict) and obj:
                rows.append((no, obj))
                continue
        stray.append((no, s))
        if len(stray) > allowed:
            return None
    return rows, stray


def compress_ndjson(parsed, budget: int, full: int | None = None) -> tuple[str, bool] | None:
    rows, stray = parsed
    items = [obj for _, obj in rows]
    numbers = [no for no, _ in rows]
    for opts in [_Opts(lossless=True)] + _LEVELS:
        if opts.lossless and stray:
            continue
        spec = _table_spec(items, opts)
        if spec is None:
            if opts.lossless:
                continue
            return None  # heterogeneous records: let the line strategies handle it
        tables: list[str] = []
        _table(items, spec, opts, tables, "records", numbers=numbers)
        body = tables[0]
        if stray:
            shown = [f"{no}: {s[:200]}" for no, s in stray if IMPORTANT.search(s)][:5] or [
                f"{no}: {s[:200]}" for no, s in stray[:3]
            ]
            body += f"\n{len(stray)} non-JSON lines not in the table, e.g.:\n" + "\n".join(shown)
        if len(body) <= ((full or budget) if opts.lossless else budget):
            return body, opts.lossless
    return body, False


# --- rendering ---------------------------------------------------------------

def _render(obj, opts: _Opts) -> str:
    tables: list[str] = []
    skeleton = _walk(obj, opts, tables, 0, "")
    if isinstance(skeleton, str) and skeleton.startswith("<T1:") and len(tables) == 1:
        return tables[0]  # the document *is* one table: no skeleton needed
    body = json.dumps(skeleton, separators=(",", ":"), ensure_ascii=False)
    if tables:
        return body + "\n\n" + "\n\n".join(tables)
    return body


def _walk(node, opts: _Opts, tables: list, depth: int, path: str):
    if isinstance(node, list):
        if tables is not None and len(node) >= MIN_TABLE_ROWS:
            spec = _table_spec(node, opts)
            if spec is not None:
                return _table(node, spec, opts, tables, path or "$")
        if opts.lossless:
            return [_walk(x, opts, tables, depth + 1, path) for x in node]
        if depth >= opts.max_depth:
            return f"[…{len(node)} items]"
        keep = opts.sample_head + opts.sample_tail
        if len(node) > keep + 1:
            elided = node[opts.sample_head : len(node) - opts.sample_tail]
            head = [_walk(x, opts, tables, depth + 1, path) for x in node[: opts.sample_head]]
            tail = [_walk(x, opts, tables, depth + 1, path) for x in node[-opts.sample_tail :]]
            return head + [_marker(elided)] + tail
        return [_walk(x, opts, tables, depth + 1, path) for x in node]
    if isinstance(node, dict):
        if opts.lossless:
            return {k: _walk(v, opts, tables, depth + 1, _join(path, k)) for k, v in node.items()}
        if depth >= opts.max_depth:
            return f"{{…{len(node)} keys}}"
        items = list(node.items())
        dropped = []
        if len(items) > opts.max_keys:
            tail_n = min(5, opts.max_keys // 4)
            dropped = [k for k, _ in items[opts.max_keys - tail_n : len(items) - tail_n]]
            items = items[: opts.max_keys - tail_n] + items[len(items) - tail_n :]
        out = {k: _walk(v, opts, tables, depth + 1, _join(path, k)) for k, v in items}
        if dropped:
            names = ", ".join(str(k) for k in dropped)
            out[f"…+{len(dropped)} keys"] = names if len(names) <= 300 else names[:300] + "…"
        return out
    if isinstance(node, str):
        return node if opts.lossless else _clip_str(node, opts.max_str)
    return node


def _join(path: str, key) -> str:
    return f"{path}.{key}" if path else str(key)


def _clip_str(s: str, max_str: int, short: bool = False) -> str:
    m = _HEX_RE.match(s)
    if m:
        prefix, hexpart = m.group(1) or "", m.group(2)
        return prefix + hexpart[:_HEX_KEEP] + f"…[+{len(hexpart) - _HEX_KEEP} hex]"
    if _BLOB_RE.match(s):
        return s[:_BLOB_KEEP] + f"…[+{len(s) - _BLOB_KEEP} b64ish]"
    s = _HEX_RUN_RE.sub(
        lambda m: m.group()[:_HEX_KEEP] + f"…[+{len(m.group()) - _HEX_KEEP} hex]", s
    )
    if len(s) > max_str:
        return s[:max_str] + ("…" if short else f"… [+{len(s) - max_str} chars]")
    return s


def _marker(elided: list) -> str:
    n = len(elided)
    if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in elided):
        return f"… {n} more numbers ({min(elided)}–{max(elided)})"
    if all(isinstance(x, str) for x in elided):
        return f"… {n} more strings ({len(set(elided))} distinct)"
    keys = list(dict.fromkeys(k for item in elided if isinstance(item, dict) for k in item))
    if keys:
        shown = ", ".join(str(k) for k in keys[:12]) + (", …" if len(keys) > 12 else "")
        return f"… {n} more items, keys: [{shown}]"
    return f"… {n} more items"


# --- tables ------------------------------------------------------------------

@dataclass
class _Spec:
    cols: list            # column paths shown
    rows: list            # flattened rows: {path: value}
    constants: dict       # path -> value identical in every row
    untabulated: list     # list-valued / dropped paths, described but not shown
    nested: bool          # records had nested structure (table is a projection)


def _flatten(item: dict, prefix: str, out: dict, complex_paths: dict, depth: int = 0) -> bool:
    """Scalar leaves reachable through dicts. Returns True if nesting was seen."""
    nested = False
    for k, v in item.items():
        p = f"{prefix}{k}"
        if isinstance(v, dict) and v and depth < 4:
            nested = True
            _flatten(v, p + ".", out, complex_paths, depth + 1)
        elif isinstance(v, (dict, list)) and v and not _small(v):
            nested = True
            complex_paths[p + ("[]" if isinstance(v, list) else "{}")] = None
        else:
            out[p] = v
    return nested


def _small(value) -> bool:
    if not all(not isinstance(x, (dict, list)) for x in (value if isinstance(value, list) else value.values())):
        return False
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False)) <= 40


def _table_spec(items: list, opts: _Opts) -> _Spec | None:
    if not all(isinstance(x, dict) and x for x in items):
        return None
    n = len(items)
    rows, complex_paths, nested = [], {}, False
    presence: Counter = Counter()
    for item in items:
        flat: dict = {}
        nested |= _flatten(item, "", flat, complex_paths)
        rows.append(flat)
        presence.update(flat.keys())
    cols = list(presence)  # first-seen order
    if not cols:
        return None

    if opts.lossless:
        # exact: every key a column, records must be flat and reasonably dense
        cells = sum(len(r) for r in rows)
        if nested or len(cols) > 40 or cells < 0.6 * n * len(cols):
            return None
        return _Spec(cols, rows, {}, [], False)

    constants = {}
    for c in cols:
        if presence[c] == n:
            first = rows[0][c]
            if all(r[c] == first and type(r[c]) is type(first) for r in rows):
                constants[c] = first
    shown = [c for c in cols if c not in constants and presence[c] >= 0.6 * n]
    sparse = [c for c in cols if c not in constants and presence[c] < 0.6 * n]
    if not shown:
        if len(constants) == len(cols) and not nested:
            shown, constants = cols[:MAX_COLS], {}  # identical rows: still a table
        else:
            return None
    dropped = []
    if len(shown) > MAX_COLS:
        # keep the shallowest, shortest columns; they carry identity and status
        def cost(c):
            sample = rows[:: max(1, n // 50)]
            width = sum(len(str(r.get(c, ""))) for r in sample) / len(sample)
            return (c.count("."), width)
        ranked = sorted(shown, key=cost)[:MAX_COLS]
        dropped = [c for c in shown if c not in ranked]
        shown = [c for c in shown if c in ranked]
    # a table must represent most of each record, or sampling whole items is more honest
    leaves = sum(len(r) for r in rows) + n * len(complex_paths)
    covered = sum(1 for r in rows for c in r if c in constants or c in shown)
    if leaves and covered < 0.5 * leaves:
        return None
    return _Spec(shown, rows, constants, list(complex_paths) + dropped + sparse, nested)


def _cell(value, opts: _Opts) -> str:
    if value is _MISSING:
        return ""
    if isinstance(value, str):
        s = value if opts.lossless else _clip_str(value, opts.max_cell, short=True)
        if (not s or s != s.strip() or s[0] == '"' or _LITERAL_LOOKALIKE.match(s)
                or "\t" in s or "\n" in s or "\r" in s):
            return json.dumps(s, ensure_ascii=False)
        return s
    text = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    if not opts.lossless and len(text) > opts.max_cell:
        text = text[: opts.max_cell] + "…"
    return text


def _table(items: list, spec: _Spec, opts: _Opts, tables: list, path: str, numbers=None) -> str:
    ref = f"T{len(tables) + 1}"
    tables.append("")  # reserve the slot: nested tables rendered below must not take it
    n = len(items)
    label, unit = ("line", "lines") if numbers else ("#", "rows")
    numbers = numbers or list(range(n))

    if opts.lossless or n <= (opts.table_head + opts.table_tail) * 3 // 2:
        show, notable = list(range(n)), []
    else:
        base = set(range(opts.table_head)) | set(range(n - opts.table_tail, n))
        notable = _notable_rows(items, base, opts.notable)
        show = sorted(base | set(notable))

    head = f"{ref} {path}: {n} rows × {len(spec.cols)} cols"
    if len(show) < n:
        head += f"; showing first {opts.table_head}, last {opts.table_tail}"
        if notable:
            head += f", {len(notable)} notable"
        lines = [head, "\t".join([label] + spec.cols)]
    else:
        lines = [head + " (all rows)", "\t".join(spec.cols)]

    prev = -1
    for i in show:
        if i != prev + 1:
            lines.append(f"[… {unit} {numbers[prev + 1]}–{numbers[i - 1]} elided …]")
        cells = [_cell(spec.rows[i].get(c, _MISSING), opts) for c in spec.cols]
        if len(show) < n:
            cells.insert(0, str(numbers[i]))
        lines.append("\t".join(cells))
        prev = i
    if prev != n - 1:
        lines.append(f"[… {unit} {numbers[prev + 1]}–{numbers[n - 1]} elided …]")

    if len(show) < n:
        lines.extend(_profile(items, n))
    if len(show) < n or (spec.constants and not opts.lossless):
        consts = _constants(items)
        consts += [f"{c}={_cell(v, opts)}" for c, v in spec.constants.items()
                   if isinstance(v, (dict, list))]  # not scalar leaves: stats never saw them
        if consts:
            lines.append("same in every row: " + ", ".join(consts))
    if spec.untabulated:
        names = ", ".join(spec.untabulated[:20]) + (", …" if len(spec.untabulated) > 20 else "")
        lines.append(f"not tabulated: {names}")
    if spec.nested and opts.example:
        example = json.dumps(
            _walk(items[0], opts, None, 1, path), separators=(",", ":"), ensure_ascii=False
        )
        if len(example) > opts.example:
            example = example[: opts.example] + "…"
        lines.append(f"{unit[:-1]} {numbers[0]} in full: {example}")
    tables[int(ref[1:]) - 1] = "\n".join(lines)
    return f"<{ref}: {n} rows>"


# --- profile and notable rows --------------------------------------------------

_analysis_cache: dict = {}


def _deep_leaves(node, prefix: str, out: list, depth: int = 0) -> list:
    """(path, scalar) pairs through dicts and lists; list indices are dropped."""
    if isinstance(node, dict):
        if depth < 6:
            for k, v in node.items():
                _deep_leaves(v, f"{prefix}.{k}" if prefix else str(k), out, depth + 1)
    elif isinstance(node, list):
        if depth < 6:
            for v in node[:50]:
                _deep_leaves(v, prefix + "[]", out, depth + 1)
    elif isinstance(node, (str, int, float, bool)) or node is None:
        if isinstance(node, str) and len(node) > 120:
            node = node[:120]
        out.append((prefix, (type(node).__name__, node)))
    return out


def _analyse(items: list):
    """(leaves per row, value counters per path), computed once per array."""
    key = id(items)
    hit = _analysis_cache.get(key)
    if hit is not None and hit[0] is items:
        return hit[1], hit[2]
    leaves = [_deep_leaves(item, "", []) for item in items]
    stats: dict[str, Counter] = {}
    for row in leaves:
        for path, typed in row:
            stats.setdefault(path, Counter())[typed] += 1
    _analysis_cache.clear()
    _analysis_cache[key] = (items, leaves, stats)
    return leaves, stats


def _show_value(value) -> str:
    if isinstance(value, str):
        return value if len(value) <= 28 else value[:28] + "…"
    return json.dumps(value)


def _profile(items: list, n: int) -> list[str]:
    _, stats = _analyse(items)
    dist, ranges, unique, other = [], [], [], []
    for path, counter in stats.items():
        if len(counter) == 1:
            continue  # constant: reported separately
        total = sum(counter.values())
        values = [v for _, v in counter]
        if len(counter) <= DISTRIBUTION_MAX:
            parts = ", ".join(f"{_show_value(v)} ×{c}" for (_, v), c in counter.most_common())
            dist.append(f"{path}: {parts}")
        elif all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
            ranges.append(f"{path} {min(values)}–{max(values)}")
        elif len(counter) == total:
            unique.append(path)
        else:
            other.append(f"{path} ({len(counter)} distinct)")
    lines = []
    room = MAX_PROFILE_PATHS
    if dist:
        lines.append(f"all {n} rows — " + " · ".join(dist[:room]))
        room -= len(dist[:room])
    if ranges and room > 0:
        lines.append("ranges — " + " · ".join(ranges[:room]))
        room -= len(ranges[:room])
    rest = []
    if unique and room > 0:
        rest.append("unique per row: " + ", ".join(unique[:room]))
    if other and room > 0:
        rest.append("varied: " + ", ".join(other[:room]))
    if rest:
        lines.append(" · ".join(rest))
    return lines


def _constants(items: list, cap: int = 16) -> list[str]:
    _, stats = _analyse(items)
    out = [f"{path}={_show_value(next(iter(counter))[1])}"
           for path, counter in stats.items() if len(counter) == 1]
    return out[:cap] + ([f"+{len(out) - cap} more"] if len(out) > cap else [])


def _notable_rows(items: list, already: set, cap: int) -> list[int]:
    """Rows a head/tail sample would hide but a reader would ask about: a rare
    value in an otherwise low-variety field, or an error-ish string. One row
    per distinct reason, so a flood of identical errors costs one row."""
    n = len(items)
    if cap <= 0 or n < 8:
        return []
    leaves, stats = _analyse(items)
    rare = {
        (path, typed)
        for path, counter in stats.items()
        if 2 <= len(counter) <= DISTRIBUTION_MAX and sum(counter.values()) >= 8
        for typed, count in counter.items()
        if count <= min(RARE_COUNT, max(1, sum(counter.values()) // 10))
    }
    # fields that differ on every row (ids, timestamps) say nothing about *kind*
    per_row = {p for p, c in stats.items() if len(c) >= 0.9 * sum(c.values())}

    def is_error(row) -> bool:
        return any(isinstance(v, str) and IMPORTANT.search(v) for _, (_, v) in row)

    def kind(row) -> tuple:
        return tuple(_DIGITS.sub("#", v) for p, (_, v) in row
                     if isinstance(v, str) and p not in per_row)

    errors = [i for i, row in enumerate(leaves) if is_error(row)]
    use_errors = 0 < len(errors) <= max(6, n // 20)
    error_rows = set(errors) if use_errors else set()

    picked, seen = [], set()
    for i, row in enumerate(leaves):
        reason = next(((p, t) for p, t in row if (p, t) in rare), None)
        if reason is None and i in error_rows:
            reason = ("!", kind(row))
        if reason is None or reason in seen:
            continue
        seen.add(reason)
        if i not in already:
            picked.append(i)
            if len(picked) >= cap:
                break
    return picked
