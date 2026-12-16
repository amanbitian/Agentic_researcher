"""Deterministic checks: exact quote location, numbers/units, safe arithmetic."""
from __future__ import annotations

import ast
import math
import operator
import re
import statistics
import unicodedata

from app.evidence.meaning import measurements

TRANSLATE = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-",
                           "—": "-", "−": "-", "\u00ad": None, " ": " "})


def _folded(text: str) -> tuple[str, list[int]]:
    """Whitespace/quote-folded copy plus a map from each folded index back to the original."""
    out: list[str] = []
    index: list[int] = []
    pending = False
    for position, char in enumerate(text):
        for part in unicodedata.normalize("NFKC", char).translate(TRANSLATE):
            if part.isspace():
                pending = bool(out)
                continue
            if pending:
                out.append(" ")
                index.append(position)
                pending = False
            out.append(part.lower())
            index.append(position)
    # PDF lines break words ("fa- voured"), so a hyphen between letters is ignored on both sides of a match.
    keep: list[int] = []
    i = 0
    while i < len(out):
        if out[i] == "-" and keep and out[keep[-1]].isalpha():
            j = i + 2 if i + 1 < len(out) and out[i + 1] == " " else i + 1
            if j < len(out) and out[j].isalpha():
                i = j
                continue
        keep.append(i)
        i += 1
    return "".join(out[k] for k in keep), [index[k] for k in keep]


def locate_quote(quote: str, text: str) -> tuple[int, int] | None:
    """Offsets of the quote in the original text, or None. Paraphrases do not match."""
    needle, _ = _folded(quote.strip().strip('"'))
    haystack, index = _folded(text)
    if len(needle) < 12:
        return None
    found = haystack.find(needle)
    if found < 0:
        return None
    return index[found], index[found + len(needle) - 1] + 1


NUMBER_RE = re.compile(
    r"(?<![\w.])(-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?)"
    r"\s*(percentage points?|pp\b|percent\b|%|thousand\b|million\b|billion\b|trillion\b)?", re.I)
SCALE = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12}


def numbers(text: str) -> list[tuple[float, str]]:
    out = []
    for match in NUMBER_RE.finditer(text):
        value = float(match.group(1).replace(",", ""))
        unit = (match.group(2) or "").lower()
        if unit in SCALE:
            value, unit = value * SCALE[unit], ""
        elif unit in {"%", "percent"}:
            unit = "%"
        elif unit:
            unit = "pp"
        out.append((value, unit))
    return out


def needs_unit_conversion(claim: str, evidence: str) -> bool:
    """True when a figure matches its evidence only after converting units, which language models do badly."""
    available = [value for value, _ in numbers(evidence)]
    return any(not any(math.isclose(value, other, rel_tol=1e-9, abs_tol=1e-9) for other in available)
               for value, _ in numbers(claim)) and not numeric_problems(claim, evidence)


def numeric_problems(claim: str, evidence: str) -> list[str]:
    """Every number in a claim must appear in its evidence with a compatible unit."""
    available = numbers(evidence)
    measured = [(d, b) for _, d, b in measurements(evidence) if d]
    # The same quantity written in another unit of its kind: 1.5 GB for 1500 MB.
    converted = {v for v, d, b in measurements(claim) if d and any(
        d == other and math.isclose(b, base, rel_tol=1e-6) for other, base in measured)}
    problems = []
    for value, unit in numbers(claim):
        same = [u for v, u in available if math.isclose(v, value, rel_tol=1e-9, abs_tol=1e-9)]
        if not same and value not in converted:
            problems.append(f"number {value:g}{unit} does not appear in the quoted evidence")
        elif unit == "%" and "%" not in same and "pp" in same:
            problems.append(f"{value:g}: claim says percent, evidence says percentage points")
        elif unit == "pp" and "pp" not in same and "%" in same:
            problems.append(f"{value:g}: claim says percentage points, evidence says percent")
    return problems


# Words for parts and interfaces, not for a particular product or variant.
GENERIC_ACRONYMS = {"API", "BEC", "CPU", "ESC", "GPS", "GPU", "HDMI", "LCD", "LED", "PDF", "PWM", "RAM", "UART", "USB", "VTX"}


def borrowed_names(claim: str, question: str, evidence: str) -> list[str]:
    """A product or model name the claim took from the question although its source never says it.

    Small models attach the name being asked about to whatever page they are reading, so one board's figures
    are reported as another's. Only name-like words (AIO, SpeedyBee) are checked.
    """
    found = evidence.lower()
    names = set(re.findall(r"\b(?:[A-Z]{3,}|[A-Za-z]*[a-z][A-Z][A-Za-z]*)\b", question)) - GENERIC_ACRONYMS
    return [f"'{name}' comes from the question; the source does not say it" for name in sorted(names)
            if re.search(rf"\b{name}\b", claim, re.I) and name.lower() not in found]


def relative_change(old: float, new: float) -> float:
    if old == 0:
        raise ValueError("relative change from zero is undefined")
    return (new - old) / abs(old) * 100.0


UNITS = {
    "length": {"mm": 1e-3, "cm": 1e-2, "m": 1.0, "km": 1e3, "in": 0.0254, "ft": 0.3048, "mi": 1609.344},
    "mass": {"mg": 1e-6, "g": 1e-3, "kg": 1.0, "t": 1e3, "lb": 0.45359237},
    "time": {"ms": 1e-3, "s": 1.0, "min": 60.0, "h": 3600.0, "d": 86400.0},
    "data": {"B": 1.0, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12, "KiB": 1024.0, "MiB": 1024.0**2,
             "GiB": 1024.0**3, "TiB": 1024.0**4},
    "power": {"W": 1.0, "kW": 1e3, "MW": 1e6},
}


def convert(value: float, source: str, target: str) -> float:
    for table in UNITS.values():
        if source in table and target in table:
            return value * table[source] / table[target]
    raise ValueError(f"cannot convert {source} to {target}")


BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
          ast.Pow: operator.pow, ast.Mod: operator.mod, ast.FloorDiv: operator.floordiv}
FUNCTIONS = {"sqrt": math.sqrt, "log": math.log, "log10": math.log10, "exp": math.exp, "abs": abs,
             "round": round, "min": min, "max": max, "mean": lambda *a: statistics.fmean(a),
             "median": lambda *a: statistics.median(a), "stdev": lambda *a: statistics.stdev(a),
             "relative_change": relative_change}


def calculate(expression: str) -> float:
    """Arithmetic over literals and a fixed function list. No names, attributes or subscripts."""
    if len(expression) > 500:
        raise ValueError("expression too long")

    def walk(node: ast.AST, depth: int = 0) -> float:
        if depth > 40:
            raise ValueError("expression too deeply nested")
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = walk(node.operand, depth + 1)
            return value if isinstance(node.op, ast.UAdd) else -value
        if isinstance(node, ast.BinOp) and type(node.op) in BINARY:
            left, right = walk(node.left, depth + 1), walk(node.right, depth + 1)
            if isinstance(node.op, ast.Pow) and (abs(right) > 100 or abs(left) > 1e100):
                raise ValueError("exponent too large")
            return BINARY[type(node.op)](left, right)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FUNCTIONS
                and not node.keywords and len(node.args) <= 1000):
            return float(FUNCTIONS[node.func.id](*[walk(a, depth + 1) for a in node.args]))
        raise ValueError("only numbers, arithmetic and listed functions are allowed")

    result = walk(ast.parse(expression, mode="eval").body)
    if not isinstance(result, float) or not math.isfinite(result):
        raise ValueError("result is not a finite real number")
    return result
