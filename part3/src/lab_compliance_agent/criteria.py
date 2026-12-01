"""Compile numeric SOP acceptance tables into validation criteria."""

from __future__ import annotations

import json
import os
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .knowledge import SOPSection

NUMBER = r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)"
RANGE = re.compile(rf"({NUMBER})\s*(?:-|to)\s*({NUMBER})", re.I)
COMPARISON = re.compile(rf"(<=|>=|≤|≥|<|>)\s*({NUMBER})")
CONDITION = re.compile(rf"(.+?)\s*\(at\s+({NUMBER})\s*(\S[^()]*)\)", re.I)


# Shared vocabulary is organized by measurement type, independent of the SOP catalog.
PARAMETER_ALIASES = {
    "ph": ("acidity", "buffer pH"),
    "conductivity": ("conductance",),
    "temperature": ("temp",),
    "relative humidity": ("humidity", "RH"),
    "retention time rsd": ("retention-time RSD", "RT RSD"),
    "peak area rsd": ("area RSD",),
    "usp tailing factor": ("tailing factor", "tailing"),
    "usp resolution (adjacent)": ("USP resolution", "resolution", "adjacent resolution"),
    "theoretical plates": ("plate count", "plates"),
    "system suitability injections": ("suitability injections", "injections"),
}
UNIT_ALIASES = {
    "°C": ("ºc", "c", "celsius", "degc"),
    "°F": ("ºf", "f", "fahrenheit", "degf"),
    "%": ("percent", "percentage"),
    "µS/cm": ("μs/cm", "us/cm", "µs cm-1"),
    "-": ("dimensionless", "none"),
    "count": ("counts",),
}
CONTEXT_ALIASES = {
    "laboratory areas": ("laboratory area", "lab area"),
    "refrigerator": ("fridge", "cold storage"),
    "freezer": ("freezing",),
}
GENERIC_CONTEXT_WORDS = set(
    "a an and the for of in to at acceptance criteria criterion limit limits requirements "
    "procedure monitoring preparation range measurement system suitability calibration "
    "laboratory areas area storage cold environmental temperature humidity".split()
)
TEMPERATURE_UNIT = re.compile(r"[°º]\s*([CF])\b", re.I)


def unit_aliases(unit: str) -> list[str]:
    return [unit, *UNIT_ALIASES.get(unit, ())]


def context_terms(text: str, parameter: str) -> set[str]:
    terms = {word.removesuffix("s") for word in re.findall(r"[a-z]{3,}", text.casefold())}
    return terms - GENERIC_CONTEXT_WORDS - set(re.findall(r"[a-z]+", parameter.casefold()))


def inferred_unit(parameter: str, bounds: dict[str, Any], temperature_units: set[str]) -> str | None:
    if parameter.casefold() == "temperature" and len(temperature_units) == 1:
        return next(iter(temperature_units))
    if parameter.casefold() == "relative humidity":
        values = [Decimal(bounds[key]) for key in ("lower", "upper") if bounds[key] is not None]
        if all(0 <= value <= 100 for value in values) and max(values) > 1:
            return "%"
    return None


def acceptance_rows(content: str) -> Iterator[dict[str, str]]:
    columns: list[str] = []
    for line in content.splitlines():
        if not line.startswith("|"):
            columns = []
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if {"parameter", "acceptable range"} <= {cell.casefold() for cell in cells}:
            columns = [cell.casefold() for cell in cells]
        elif columns and len(cells) == len(columns) and not re.fullmatch(r":?-+:?", cells[0]):
            yield dict(zip(columns, cells, strict=True))


def bounds_for(value: str) -> dict[str, Any] | None:
    value = value.translate(str.maketrans("–—−", "---"))
    if span := RANGE.fullmatch(value):
        lower, upper = span.groups()
        if Decimal(lower) <= Decimal(upper):
            return dict(lower=lower, upper=upper, lower_inclusive=True, upper_inclusive=True)
    if comparison := COMPARISON.fullmatch(value):
        operator, limit = comparison.groups()
        inclusive = operator in {"<=", ">=", "≤", "≥"}
        if operator in {"<", "<=", "≤"}:
            return dict(lower=None, upper=limit, lower_inclusive=None, upper_inclusive=inclusive)
        return dict(lower=limit, upper=None, lower_inclusive=inclusive, upper_inclusive=None)
    return None


def compile_criteria(
    sections: list[SOPSection], source_hashes: dict[str, str],
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    temperature_units: dict[str, set[str]] = defaultdict(set)
    rows = []
    for section in sections:
        temperature_units[section.file].update(
            f"°{match.upper()}" for match in TEMPERATURE_UNIT.findall(f"{section.heading} {section.content}")
        )
        for row in acceptance_rows(section.content):
            raw_parameter = row["parameter"]
            if not raw_parameter or not (bounds := bounds_for(row["acceptable range"])):
                continue
            condition = CONDITION.fullmatch(raw_parameter)
            # A qualifier with an unrecognized measurement condition needs explicit review.
            if re.search(r"\(\s*at\b", raw_parameter, re.I) and not condition:
                continue
            parameter = condition[1].strip() if condition else raw_parameter
            rows.append((section, row, parameter, bounds, condition))

    occurrences = Counter((section.sop_id, parameter.casefold()) for section, _, parameter, _, _ in rows)
    corpus_occurrences = Counter(parameter.casefold() for _, _, parameter, _, _ in rows)
    for section, row, parameter, bounds, condition in rows:
        unit = row.get("unit")
        if "unit" not in row:
            unit = inferred_unit(parameter, bounds, temperature_units[section.file])
        if not unit:
            continue
        slug = re.sub(r"[^a-z0-9]+", "-", parameter.lower()).strip("-")
        if not slug:
            continue
        identifier = slug
        if condition:
            value, condition_unit = condition.groups()[1:]
            unit_id = re.sub(r"[^a-z0-9]+", "-", condition_unit.lower()).strip("-")
            identifier = f"{identifier}-{value}{unit_id}"
        base_id = f"{section.sop_id}-r{section.revision}-{section.section}-"
        repeated = occurrences[(section.sop_id, parameter.casefold())] > 1
        context = context_terms(section.heading, parameter)
        for label, aliases in CONTEXT_ALIASES.items():
            if label in section.heading.casefold():
                context.update(aliases)
        if not repeated:
            context.update(context_terms(section.title, parameter))
            context.add(section.sop_id.lower())

        if condition and corpus_occurrences[parameter.casefold()] == 1:
            context.clear()
        if repeated and not context:
            continue
        criterion = {
            "id": base_id + identifier,
            "sop_id": section.sop_id,
            "revision": section.revision,
            "section": section.section,
            "parameter": parameter,
            "aliases": [parameter, *PARAMETER_ALIASES.get(parameter.casefold(), ())],
            "context": f"{section.title} · {section.heading}",
            "context_tokens": sorted(context),
            "unit": unit,
            "unit_aliases": unit_aliases(unit),
            "unit_optional": unit in {"-", "count"},
            "scope": section.title,
            "source_file": section.file,
            "source_sha256": source_hashes[section.file],
            **bounds,
        }
        if condition:
            value, condition_unit = condition.groups()[1:]
            criterion["measurement_condition"] = {
                "value": value,
                "unit": condition_unit,
                "unit_aliases": unit_aliases(condition_unit),
            }
        results.append(criterion)
    return results


def read_catalog(path: Path) -> dict[str, Any] | None:
    try:
        document = json.loads(path.read_bytes())
    except FileNotFoundError:
        return None
    if not isinstance(document, dict) or not isinstance(document.get("criteria"), list):
        raise ValueError(f"{path.name} must contain a criteria list")
    return document


def write_catalog(path: Path, document: dict[str, Any]) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(document, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.link(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
