"""Deterministic checks of what a claim *means*: units, direction, which subject a value belongs to,
abbreviations and version names. They only ever reject; a model can never override them."""
from __future__ import annotations

import math
import re

# unit -> (dimension, factor to the dimension's base)
UNITS: dict[str, tuple[str, float]] = {
    "%": ("percent", 1), "percent": ("percent", 1), "pp": ("points", 1), "percentage point": ("points", 1),
    **{u: ("data", f) for u, f in {"bytes": 1, "kb": 1e3, "mb": 1e6, "gb": 1e9, "tb": 1e12, "kib": 1024,
                                   "mib": 1024**2, "gib": 1024**3, "tib": 1024**4}.items()},
    **{u: ("time", f) for u, f in {"ms": 1e-3, "millisecond": 1e-3, "s": 1, "sec": 1, "second": 1, "min": 60,
                                   "minute": 60, "h": 3600, "hour": 3600, "day": 86400, "week": 604800}.items()},
    **{u: ("frequency", f) for u, f in {"hz": 1, "khz": 1e3, "mhz": 1e6, "ghz": 1e9}.items()},
    "w": ("power", 1), "watt": ("power", 1), "kw": ("power", 1e3), "v": ("voltage", 1), "volt": ("voltage", 1),
    "mv": ("voltage", 1e-3), "ma": ("current", 1e-3), "amp": ("current", 1), "mg": ("mass", 1e-6),
    "g": ("mass", 1e-3), "kg": ("mass", 1), "mm": ("length", 1e-3), "cm": ("length", 1e-2),
    "km": ("length", 1e3), "°c": ("celsius", 1), "°f": ("fahrenheit", 1),
}
COUNTED = ("session", "sample", "user", "query", "queries", "parameter", "token", "passage", "stud", "participant",
           "document", "case", "request", "claim", "example", "task", "dataset", "country", "countries")
SCALE = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12}
MEASURE_RE = re.compile(
    r"(?<![\w.])(-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?)"
    r"(?:\s*(thousand|million|billion|trillion)\b)?"
    r"(?:\s*-?\s*(percentage points?|%|°[cf]|[A-Za-z]+))?", re.I)
UP = re.compile(r"\b(increas\w*|rose|rise[sn]?|rising|grow\w*|grew|higher|raise[sd]?|raising|gain\w*|boost\w*|"
                r"doubl\w*|tripl\w*)\b", re.I)
DOWN = re.compile(r"\b(decreas\w*|reduc\w*|lower\w*|fall\w*|fell|drop\w*|declin\w*|shr[iau]nk\w*|fewer|halv\w*)\b", re.I)
NEGATION = re.compile(r"\b(not|no|never|none|neither|cannot|without|fails? to|failed to)\b|n't\b", re.I)
CLAUSES = re.compile(r"[.;!?](?:\s|$)|,\s|\b(?:and|while|whereas|but|versus|vs\.?|compared(?: with| to)?|than)\b", re.I)
FILLER = set("the an of to in on for with by at as is are was were be been its it that this these those from or "
             "which their there has have had does do did per each about only also".split())


def measurements(text: str) -> list[tuple[float, str, float]]:
    """(value as written, dimension or '', value in the dimension's base unit)."""
    out = []
    for match in MEASURE_RE.finditer(text):
        value = float(match.group(1).replace(",", "")) * SCALE.get((match.group(2) or "").lower(), 1)
        word = (match.group(3) or "").lower()
        unit = word if word in UNITS else word.removesuffix("s")
        if unit in UNITS:
            dimension, factor = UNITS[unit]
        elif word.startswith(COUNTED):
            dimension, factor = "count", 1
        else:
            dimension, factor = "", 1
        out.append((value, dimension, value * factor))
    return out


def unit_problems(claim: str, evidence: str) -> list[str]:
    """A claim's figure must be the source's figure in the same kind of unit (5 GB is not 5 MB or 5%)."""
    found = measurements(evidence)
    has_percent = bool(re.search(r"%|percent", evidence, re.I))
    problems = []
    for value, dimension, base in measurements(claim):
        if not dimension:
            continue
        same_value = [d for v, d, _ in found if math.isclose(v, value, rel_tol=1e-9, abs_tol=1e-9)]
        if any(d == dimension and math.isclose(b, base, rel_tol=1e-6, abs_tol=1e-12) for _, d, b in found):
            continue  # the same quantity, possibly written in another unit of the same kind
        if "" in same_value and (dimension != "percent" or has_percent):
            continue  # a bare figure, as in a table whose heading carries the unit
        if same_value:
            problems.append(f"{value:g}: the claim's unit ({dimension}) is not the source's unit for that figure")
    return problems


def _words(text: str) -> set[str]:
    out = set()
    for word in re.findall(r"[A-Za-z][A-Za-z\-]*", text):
        if len(word) == 1 and word.isupper():
            out.add(word)  # "Model A" and "Model B" differ only here
        elif len(word) > 1 and word.lower() not in FILLER and word.lower() not in UNITS:
            out.add(word.lower())
    return out


def _clauses(text: str) -> list[tuple[set[str], list[tuple[float, str, float]]]]:
    return [(_words(part), measurements(part)) for part in CLAUSES.split(text) if part and part.strip()]


def association_problems(claim: str, evidence: str) -> list[str]:
    """A figure the source attaches to a different subject than the claim does."""
    source = _clauses(evidence)
    problems = []
    for words, found in _clauses(claim):
        for value, dimension, _ in found:
            def holds(items, value=value):
                return any(math.isclose(v, value, rel_tol=1e-9, abs_tol=1e-9) for v, _, _ in items)

            own = [len(words & w) for w, m in source if holds(m)]
            other = [len(words & w) for w, m in source
                     if not holds(m) and any(d == dimension for _, d, _ in m)]
            if own and other and max(other) > max(own):
                problems.append(f"{value:g}: the source gives this figure for a different subject")
    return problems


def direction_problems(claim: str, quote: str) -> list[str]:
    up, down = bool(UP.search(claim)), bool(DOWN.search(claim))
    if up == down:
        return []
    says_up, says_down = bool(UP.search(quote)), bool(DOWN.search(quote))
    if (up and says_down and not says_up) or (down and says_up and not says_down):
        return ["the claim says the opposite direction of change from the quote"]
    return []


def definitions(text: str) -> dict[str, str]:
    """Abbreviations the document itself defines, such as 'honest refusal (HR)' or 'HR (honest refusal)'."""
    out: dict[str, str] = {}
    for match in re.finditer(r"\(([A-Z]{2,6})s?\)", text):
        short = match.group(1)
        words = re.findall(r"[A-Za-z]+", text[max(0, match.start() - 90):match.start()])[-len(short):]
        if len(words) == len(short) and all(w[0].upper() == c for w, c in zip(words, short)):
            out.setdefault(short, " ".join(words).lower())
    for match in re.finditer(r"\b([A-Z]{2,6})s?\s*\(([A-Za-z][A-Za-z \-]{4,60})\)", text):
        short, words = match.group(1), re.findall(r"[A-Za-z]+", match.group(2))
        if len(words) == len(short) and all(w[0].upper() == c for w, c in zip(words, short)):
            out.setdefault(short, " ".join(words).lower())
    return out


def abbreviation_problems(claim: str, quote: str, defined: dict[str, str]) -> list[str]:
    """The claim spells out an abbreviation as something the document does not mean by it."""
    problems = []
    words = re.findall(r"[A-Za-z]+", claim)
    quoted = quote.lower()
    for short, long in defined.items():
        if short not in claim and short not in quote:
            continue
        for start in range(len(words) - len(short) + 1):
            phrase = words[start:start + len(short)]
            if any(w.isupper() for w in phrase) or not all(w[0].upper() == c for w, c in zip(phrase, short)):
                continue
            written = " ".join(phrase).lower()
            if written.rstrip("s") != long.rstrip("s") and written not in quoted:
                problems.append(f"'{written}' is not what {short} means in this source ('{long}')")
                break
    return problems


VERSION_RE = re.compile(r"\b([A-Z][A-Za-z]{2,})[ -]?(v?\d+(?:\.\d+)*)\b")
NOT_A_PRODUCT = set("table figure fig section chapter phase step appendix page equation january february march april "
                    "may june july august september october november december since until about over under "
                    "version the and for with from only".split())


def versions(text: str) -> set[tuple[str, str]]:
    return {(name.lower(), number.lower()) for name, number in VERSION_RE.findall(text)
            if name.lower() not in NOT_A_PRODUCT and not re.fullmatch(r"(19|20)\d\d", number)}


def version_problems(claim: str, source: str) -> list[str]:
    """A model or product version the source never names ('Opus 4.6' when the page is about 4.5)."""
    squashed = re.sub(r"[\s\-_]+", "", source.lower())
    return [f"'{name} {number}' is not named by the source" for name, number in sorted(versions(claim))
            if name + number not in squashed]


def meaning_problems(claim: str, quote: str, context: str, document: str) -> list[str]:
    """Every check above for one claim against one piece of evidence."""
    return (unit_problems(claim, f"{quote} {context}")
            + association_problems(claim, quote)
            + direction_problems(claim, quote)
            + abbreviation_problems(claim, quote, definitions(document))
            + version_problems(claim, document))


def same_statement(a: str, b: str) -> bool:
    """False whenever two near-identical sentences could mean different things."""
    if bool(NEGATION.search(a)) != bool(NEGATION.search(b)):
        return False
    if (bool(UP.search(a)), bool(DOWN.search(a))) != (bool(UP.search(b)), bool(DOWN.search(b))):
        return False
    if sorted(v for v, _, _ in measurements(a)) != sorted(v for v, _, _ in measurements(b)):
        return False
    if {d for _, d, _ in measurements(a)} != {d for _, d, _ in measurements(b)}:
        return False
    letters = lambda text: {w for w in re.findall(r"\b[B-HJ-Z]\b", text)}
    codes = lambda text: {w.lower() for w in re.findall(r"\b[A-Za-z]+\d[A-Za-z0-9]*\b", text)}  # Q4, V3, K2
    return versions(a) == versions(b) and letters(a) == letters(b) and codes(a) == codes(b)


def apparently_disagree(a: str, b: str) -> bool:
    """Two statements about the same thing that give different figures, or where only one is negated. Without
    both, "these differ by conditions" is just two separate facts."""
    def words(text: str) -> set[str]:
        return {w[:5] for w in re.findall(r"[a-z]{3,}", text.lower()) if w not in {"the", "and", "are", "for", "that", "with", "not", "never"}}

    left, right = words(a), words(b)
    if not left or len(left & right) / len(left | right) < 0.4:
        return False
    negation = re.compile(r"\b(?:not|no|never|cannot)\b|n't\b", re.I)
    if bool(negation.search(a)) != bool(negation.search(b)):
        return True
    # A version number names what is described; it is not a figure measured about it.
    unversioned = [VERSION_RE.sub(lambda m: m.group(0) if m.group(1).lower() in NOT_A_PRODUCT else m.group(1), text)
                   for text in (a, b)]
    figures = [{(d, round(base, 6)) for _, d, base in measurements(text)} for text in unversioned]
    # Each gives a figure of some kind that the other does not: "8 to 10 W" against "8 to 12 W".
    return any({v for d, v in figures[0] - figures[1] if d == kind} and {v for d, v in figures[1] - figures[0] if d == kind}
               for kind in {d for d, _ in figures[0]})
