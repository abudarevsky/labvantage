"""Local SOP parsing and reviewed numeric criteria."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from .config import DEFAULT_TENANT, validate_tenant_id
from .criteria import compile_criteria, read_catalog, write_catalog
from .retrieval import SOP_ID_RE, RetrievalAdapter, build_retrieval, requested_sop_id, requested_sop_ids

ROOT = Path(__file__).resolve().parents[2]
SOP_DIR = ROOT / "data" / "sops"
CRITERIA_PATH = ROOT / "data" / "criteria.json"
TOKEN_RE = re.compile(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", re.IGNORECASE)
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
NUMBERED_HEADING_RE = re.compile(r"^(\d+(?:\.\d+)*)(?:\.)?\s+(.+)$")

SEARCH_STOP_WORDS = set(
    "a an and are at be by for from how i in is it of on or s that the this to was what when where which with".split()
)
NUMBER_RE = re.compile(r"(?<![A-Za-z])[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?")
READING_CONNECTOR = r"\s*(?:(?:reading|value|was|is|of)\s+|[:=]\s*)*"
CONDITION_CONNECTOR = (
    r"(?:\s+(?:for|in)\s+(?:[\w-]+\s+){0,4}?batch\s+[\w-]+)?"
    r"\s*,?\s+(?:(?:was\s+)?(?:measured|recorded|taken)\s+)?at\s*"
)


def alias_pattern(alias: str) -> str:
    return rf"(?<!\w){re.escape(alias)}(?!\w)"


def has_alias(text: str, aliases: list[str] | tuple[str, ...]) -> bool:
    return any(re.search(alias_pattern(alias), text, re.I) for alias in aliases)


def unit_pattern(aliases: list[str]) -> str:
    # Spaces around unit components are optional, but the complete unit must match.
    alternatives = [
        r"\s*".join(re.escape(part) for part in re.findall(r"\w+|[^\w\s]", alias))
        for alias in aliases if alias.strip()
    ]
    return rf"(?:{'|'.join(alternatives)})(?![\w/])"


def measurement_matches(query: str, aliases: list[str]) -> dict[int, re.Match[str]]:
    readings = {}
    for alias in aliases:
        pattern = alias_pattern(alias) + READING_CONNECTOR + rf"(?P<number>{NUMBER_RE.pattern})(?![\d.eE][\d]|[\deE])"
        for match in re.finditer(pattern, query, re.I):
            readings[match.start("number")] = match
    return readings


def condition_matches(query: str, criterion: dict[str, Any]) -> bool:
    condition = criterion["measurement_condition"]
    unit = unit_pattern(condition["unit_aliases"])
    conditions = list(re.finditer(rf"(?<![\w.])(?P<value>{NUMBER_RE.pattern})\s*{unit}", query, re.I))
    if len(conditions) != 1:
        return False
    observed = conditions[0]
    if Decimal(observed["value"]) != Decimal(condition["value"]):
        return False
    if re.search(r"\b(?:not|never|if|unless|assume[sd]?)\b", query[:observed.start()], re.I):
        return False
    if re.search(r"\b(?:not|unknown|maybe|or)\b", query[observed.end():], re.I):
        return False
    optional_unit = unit_pattern(criterion["unit_aliases"])
    # The validation tool separately rejects incompatible units on the primary reading.
    connector = rf"(?:\s*(?:{optional_unit}|[a-z]+/[a-z]+))?{CONDITION_CONNECTOR}"
    return any(
        re.fullmatch(connector, query[reading.end():observed.start()], re.I)
        for reading in measurement_matches(query, criterion["aliases"]).values()
    )


def condition_clarification(criterion: dict[str, Any]) -> str:
    condition = criterion["measurement_condition"]
    return (
        f"Please confirm whether the {criterion['parameter']} measurement "
        f"was taken at {condition['value']} {condition['unit']}."
    )


@dataclass(frozen=True, slots=True)
class SOPSection:
    sop_id: str
    revision: int
    title: str
    section: str
    heading: str
    content: str
    file: str

    def public(self, max_chars: int = 1800) -> dict[str, Any]:
        return {
            "sop_id": self.sop_id,
            "revision": self.revision,
            "title": self.title,
            "section": self.section,
            "heading": self.heading,
            "content": self.content[:max_chars],
            "file": self.file,
        }


def _section_number_and_title(raw_heading: str, inherited: str) -> tuple[str, str]:
    numbered = NUMBERED_HEADING_RE.match(raw_heading)
    if numbered:
        return numbered.group(1), numbered.group(2).strip()
    return inherited, raw_heading.strip()


def parse_sop(path: Path, *, text: str | None = None) -> list[SOPSection]:
    if text is None:
        text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    first_line = lines[0] if lines else ""
    id_match = SOP_ID_RE.search(first_line)
    revision_match = re.search(r"\*\*Revision:\*\*\s*(\d+)", text)
    if not id_match or not revision_match:
        raise ValueError(f"SOP metadata missing in {path.name}")
    sop_id = f"SOP-{id_match.group(1)}"
    revision = int(revision_match.group(1))
    title = first_line.lstrip("# ").split(":", 1)[-1].strip()
    headings: list[tuple[int, str, str]] = []
    ancestors: list[tuple[int, str]] = []
    for line_index, line in enumerate(lines):
        match = HEADING_RE.match(line)
        if not match:
            continue
        level = len(match.group(1))
        while ancestors and ancestors[-1][0] >= level:
            ancestors.pop()
        inherited = ancestors[-1][1] if ancestors else ""
        section_number, heading = _section_number_and_title(match.group(2), inherited)
        ancestors.append((level, section_number))
        headings.append((line_index, section_number, heading))

    sections: list[SOPSection] = []
    for index, (start, section_number, heading) in enumerate(headings):
        end = headings[index + 1][0] if index + 1 < len(headings) else len(lines)
        content = "\n".join(lines[start + 1 : end]).strip()
        if section_number and heading and content:
            sections.append(
                SOPSection(
                    sop_id=sop_id,
                    revision=revision,
                    title=title,
                    section=section_number,
                    heading=heading,
                    content=content,
                    file=path.name,
                )
            )
    return sections


def tokens(text: str) -> set[str]:
    return {token.casefold() for token in TOKEN_RE.findall(text)}


class KnowledgeBase:
    @classmethod
    def for_tenant(cls, tenant_id: str, *, backend: str | None = None) -> KnowledgeBase:
        tenant_id = validate_tenant_id(tenant_id)
        data = ROOT / "data"
        directory = data if tenant_id == DEFAULT_TENANT else data / "tenants" / tenant_id
        sop_dir = directory / "sops"
        criteria_path = directory / "criteria.json"
        if (
            not sop_dir.is_dir()
            or (criteria_path.exists() and not criteria_path.is_file())
            or any(path.resolve() != path for path in (directory, sop_dir, criteria_path))
            or any(path.is_symlink() for path in sop_dir.glob("*.md"))
        ):
            raise ValueError("Tenant SOP catalog is absent or invalid.")
        return cls(sop_dir, criteria_path, tenant_id=tenant_id, backend=backend)

    def __init__(
        self, sop_dir: Path = SOP_DIR, criteria_path: Path = CRITERIA_PATH, *,
        tenant_id: str = DEFAULT_TENANT, backend: str | None = None,
    ):
        self.tenant_id = validate_tenant_id(tenant_id)
        self.sop_dir = Path(sop_dir)
        self.criteria_path = Path(criteria_path)
        catalog = read_catalog(self.criteria_path)
        self.sections: list[SOPSection] = []
        source_hashes = {}
        for path in sorted(self.sop_dir.glob("*.md")):
            source = path.read_bytes()
            self.sections.extend(parse_sop(path, text=source.decode("utf-8")))
            if catalog is None:
                source_hashes[path.name] = hashlib.sha256(source).hexdigest()

        if catalog is None:
            catalog = {"criteria": compile_criteria(self.sections, source_hashes)}
            self._check_criterion_ids(catalog["criteria"])
            try:
                write_catalog(self.criteria_path, catalog)
            except FileExistsError:
                # A concurrent startup or external curator created the catalog first.
                catalog = read_catalog(self.criteria_path)
                if catalog is None:
                    raise
        self.criteria_document = catalog
        self.criteria = catalog["criteria"]
        self._check_criterion_ids(self.criteria)
        self.retrieval: RetrievalAdapter = build_retrieval(
            self.sections, self.criteria, self.sop_dir, self.tenant_id, backend,
        )

    @staticmethod
    def _check_criterion_ids(criteria: list[dict[str, Any]]) -> None:
        if len({criterion["id"] for criterion in criteria}) != len(criteria):
            raise ValueError("Criterion IDs must be unique")

    requested_sop_ids = staticmethod(requested_sop_ids)
    requested_sop_id = staticmethod(requested_sop_id)

    def search(self, query: str, sop_id: str | None = None, limit: int = 4) -> list[SOPSection]:
        return self.retrieval.search(query, sop_id, limit)

    def _parameter_candidates(self, query: str) -> list[dict[str, Any]]:
        requested_sops = self.requested_sop_ids(query)
        if len(requested_sops) > 1:
            return []
        return [
            criterion for criterion in self.criteria
            if (not requested_sops or criterion["sop_id"] in requested_sops)
            and has_alias(query, criterion["aliases"])
            and (not criterion.get("context_tokens") or has_alias(query, criterion["context_tokens"]))
            and all(has_alias(query, [term]) for term in criterion.get("required_evidence", []))
        ]

    def select_criteria(self, query: str) -> list[dict[str, Any]]:
        return [
            criterion for criterion in self._parameter_candidates(query)
            if not criterion.get("measurement_condition") or condition_matches(query, criterion)
        ]

    def measurement_condition_criterion(self, query: str) -> dict[str, Any] | None:
        candidates = self._parameter_candidates(query)
        if len(candidates) == 1 and candidates[0].get("measurement_condition"):
            return candidates[0]
        return None

    def missing_measurement_condition(self, query: str) -> dict[str, Any] | None:
        criterion = self.measurement_condition_criterion(query)
        return criterion if criterion and not condition_matches(query, criterion) else None
