"""Phonetic codes of a name (WDI05, slides 63 and 64): two names that sound alike get the same code (Schmidt, Schmitt).
Both take one word of lowercase ASCII letters (records.Person.main, normalized by overlap.normalize).
"""

from functools import lru_cache

SOUNDEX = {**dict.fromkeys("bfpv", "1"), **dict.fromkeys("cgjkqsxz", "2"), **dict.fromkeys("dt", "3"), "l": "4",
           **dict.fromkeys("mn", "5"), "r": "6"}


@lru_cache(maxsize=200_000)
def soundex(word: str) -> str:
    """Slide 63: the first letter, then the digits of the other consonants (a, e, h, i, o, u, w, y dropped), the
    same digit twice in a row once, cut or padded with 0 to one letter and three digits. PAUL, PUAL: P400."""
    if not word:
        return ""
    digits, previous = [], SOUNDEX.get(word[0])
    for d in (SOUNDEX[c] for c in word[1:] if c in SOUNDEX):
        if d != previous:
            digits.append(d)
        previous = d
    return (word[0].upper() + "".join(digits) + "000")[:4]


@lru_cache(maxsize=200_000)
def koelner(word: str) -> str:
    """Slide 64, Kölner Phonetik: a code per letter by its neighbours, the same code twice in a row once, then every 0
    removed (as the slide's examples: PAUL 15, JONES 68, JOHNSON 686). '' for a word of vowels only."""
    codes = []
    for i, c in enumerate(word):
        before, after = word[i - 1] if i else "", word[i + 1] if i + 1 < len(word) else ""
        if c in "aeijouy":
            code = "0"
        elif c == "b":
            code = "1"
        elif c == "p":
            code = "3" if after == "h" else "1"
        elif c in "dt":
            code = "8" if after and after in "csz" else "2"
        elif c in "fvw":
            code = "3"
        elif c in "gkq":
            code = "4"
        elif c == "c":
            if i == 0:
                code = "4" if after and after in "ahkloqrux" else "8"
            else:
                code = "8" if before in ("s", "z") or not (after and after in "ahkoqux") else "4"
        elif c == "x":
            code = "8" if before and before in "ckq" else "48"
        elif c == "l":
            code = "5"
        elif c in "mn":
            code = "6"
        elif c == "r":
            code = "7"
        elif c in "sz":
            code = "8"
        else:  # h and anything else
            code = ""
        codes.append(code)
    collapsed = []
    for d in "".join(codes):
        if not collapsed or collapsed[-1] != d:
            collapsed.append(d)
    return "".join(d for d in collapsed if d != "0")


def codes(tokens, code) -> frozenset:
    """The codes of the words of a name (empty codes left out)."""
    return frozenset(c for c in map(code, tokens) if c)
