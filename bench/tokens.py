"""Local token estimator (no network, no model files).

Approximates modern BPE tokenizers (Claude/GPT class) closely enough to compare
two representations of the same information:

- alphabetic words split on case boundaries, ~5 chars per subword piece
- digit runs group ~3 digits per token
- punctuation runs merge ~2 chars per token (BPE merges digraphs like `":` `},`)
- a single space merges into the following token; wider whitespace/indentation
  costs ~1 token per 4 chars

Both sides of every benchmark comparison use this same estimator, so relative
deltas are meaningful even where absolute counts drift a few percent.
"""

import math
import re

_LEX = re.compile(r"[A-Za-z]+|\d+|[^\sA-Za-z\d]+|\s+")
_CASE_SEG = re.compile(r"[A-Z]{2,}(?![a-z])|[A-Z][a-z]*|[a-z]+")


def estimate_tokens(text: str) -> int:
    total = 0
    for match in _LEX.finditer(text):
        lexeme = match.group(0)
        head = lexeme[0]
        if head.isspace():
            extra = len(lexeme) - 1  # first space rides on the next token
            total += math.ceil(extra / 4)
        elif head.isalpha():
            for seg in _CASE_SEG.findall(lexeme):
                total += max(1, math.ceil(len(seg) / 5))
        elif head.isdigit():
            total += math.ceil(len(lexeme) / 3)
        else:
            total += math.ceil(len(lexeme) / 2)
    return total
