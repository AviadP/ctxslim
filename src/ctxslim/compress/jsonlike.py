"""JSON compression: compact rendering, uniform arrays as tables, blob clipping.

Token-efficiency rationale (measured against BPE-class tokenizers):

- Pretty-printing costs real tokens for zero information — everything is
  rendered with compact separators.
- A long array of objects sharing one key set repeats every key name per item.
  Rendering it as a TSV-style table states the keys once and shows *more*
  sample rows for fewer tokens (~50%+ savings on uniform data, per the
  JSON-vs-CSV/TOON benchmarks). Irregular or deeply nested data stays JSON.
- Long runs of hex (sha256 digests, UUIDs squashed, container ids) and
  base64-ish blobs tokenize at ~2-3 chars/token and carry no readable
  information — clipped to a recognizable prefix plus length, retrievable in
  full from the store.
"""

import json
import re

TABLE_HEAD = 8  # table rows are cheap: show more samples than JSON mode
TABLE_TAIL = 3
SAMPLE_HEAD = 5  # full JSON items are expensive: sample fewer
SAMPLE_TAIL = 2
MIN_TABLE_ROWS = 12
MAX_STR = 400
MAX_CELL = 80
MAX_MARKER_KEYS = 12

_HEX_RE = re.compile(r"^(sha(?:1|256|512):)?([0-9a-fA-F]{24,})$")
_HEX_RUN_RE = re.compile(r"[0-9a-fA-F]{32,}")  # digests embedded in longer strings
_BLOB_RE = re.compile(r"^[A-Za-z0-9+/=_.:-]{200,}$")
_HEX_KEEP = 12
_BLOB_KEEP = 40


def compress_json_text(obj) -> str:
    tables: list[str] = []
    skeleton = _walk(obj, tables)
    body = json.dumps(skeleton, separators=(",", ":"), ensure_ascii=False)
    if tables:
        return body + "\n\n" + "\n\n".join(tables)
    return body


def _walk(node, tables: list):
    if isinstance(node, list):
        if len(node) >= MIN_TABLE_ROWS:
            cols = _uniform_keys(node)
            if cols is not None:
                return _table(node, cols, tables)
        if len(node) > SAMPLE_HEAD + SAMPLE_TAIL + 1:
            elided = node[SAMPLE_HEAD : len(node) - SAMPLE_TAIL]
            head = [_walk(x, tables) for x in node[:SAMPLE_HEAD]]
            tail = [_walk(x, tables) for x in node[-SAMPLE_TAIL:]]
            return head + [_marker(elided)] + tail
        return [_walk(x, tables) for x in node]
    if isinstance(node, dict):
        return {k: _walk(v, tables) for k, v in node.items()}
    if isinstance(node, str):
        return _clip_str(node)
    return node


def _clip_str(s: str):
    m = _HEX_RE.match(s)
    if m:
        prefix, hexpart = m.group(1) or "", m.group(2)
        return prefix + hexpart[:_HEX_KEEP] + f"…[+{len(hexpart) - _HEX_KEEP} hex]"
    if _BLOB_RE.match(s):
        return s[:_BLOB_KEEP] + f"…[+{len(s) - _BLOB_KEEP} b64ish]"
    s = _HEX_RUN_RE.sub(
        lambda m: m.group()[:_HEX_KEEP] + f"…[+{len(m.group()) - _HEX_KEEP} hex]", s
    )
    if len(s) > MAX_STR:
        return s[:MAX_STR] + f"… [{len(s) - MAX_STR} more chars]"
    return s


def _uniform_keys(items: list) -> list[str] | None:
    """Column order from the first item if every item is a dict with the same
    keys AND the values actually fit in table cells. Items carrying nested
    structure fall back to JSON sampling — a table of `{N keys}` placeholders
    would discard information instead of re-encoding it."""
    if not items or not isinstance(items[0], dict) or not items[0]:
        return None
    keys = list(items[0])
    keyset = set(keys)
    for item in items[1:]:
        if not isinstance(item, dict) or set(item) != keyset:
            return None
    for value in items[0].values():
        if isinstance(value, dict):
            return None
        if isinstance(value, list) and len(
            json.dumps(value, separators=(",", ":"), ensure_ascii=False)
        ) > MAX_CELL:
            return None
    return keys


def _table(items: list, cols: list[str], tables: list) -> str:
    ref = f"T{len(tables) + 1}"
    n = len(items)
    shown = items[:TABLE_HEAD] + items[-TABLE_TAIL:] if n > TABLE_HEAD + TABLE_TAIL else items
    lines = [
        f"{ref} = {n} rows × {len(cols)} cols"
        + (f" (first {TABLE_HEAD} + last {TABLE_TAIL})" if n > len(shown) else "")
        + ":",
        "\t".join(cols),
    ]
    for i, item in enumerate(shown):
        if n > len(shown) and i == TABLE_HEAD:
            lines.append(f"[… {n - len(shown)} rows elided …]")
        lines.append("\t".join(_cell(item[c]) for c in cols))
    tables.append("\n".join(lines))
    return f"<{ref}: {n} rows>"


def _cell(value) -> str:
    if isinstance(value, str):
        clipped = _clip_str(value)
        text = clipped if isinstance(clipped, str) else str(clipped)
    elif value is True or value is False or value is None:
        text = json.dumps(value)
    elif isinstance(value, (dict, list)):
        compact = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
        text = compact if len(compact) <= MAX_CELL else (
            f"{{{len(value)} keys}}" if isinstance(value, dict) else f"[{len(value)} items]"
        )
    else:
        text = str(value)
    text = text.replace("\t", " ").replace("\n", " ")
    if len(text) > MAX_CELL:
        text = text[:MAX_CELL] + "…"
    return text


def _marker(elided: list) -> str:
    keys = sorted({k for item in elided if isinstance(item, dict) for k in item})
    if keys:
        shown = ", ".join(keys[:MAX_MARKER_KEYS])
        if len(keys) > MAX_MARKER_KEYS:
            shown += ", …"
        return f"… {len(elided)} more items, keys: [{shown}]"
    return f"… {len(elided)} more items"
