"""Strands tools over the local, source-verified SOP knowledge base."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from strands import tool

from .knowledge import KnowledgeBase, condition_clarification, measurement_matches, unit_pattern

MAX_TOOL_CALLS = 8


def _summary(result: dict[str, Any]) -> str:
    if result.get("status") == "found":
        return "Found " + ", ".join(
            f"{item['sop_id']} §{item['section']}" for item in result["sections"]
        )
    if result.get("status") in {"compliant", "non_compliant"}:
        return (
            f"{result['status']}: {result['parameter']}={result['value']} {result['unit']}"
        )
    return str(result.get("message", result.get("status", "unknown")))[:240]


class InvocationTrace:
    """Per-request ordered trace populated only by executed tool wrappers."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.limit_exceeded = False

    def ensure_capacity(self) -> None:
        if len(self.calls) >= MAX_TOOL_CALLS:
            self.limit_exceeded = True
            raise RuntimeError("Tool call limit reached for this request")

    def record(self, name: str, arguments: dict[str, Any], result: dict[str, Any]) -> None:
        self.ensure_capacity()
        self.calls.append(
            {
                "name": name,
                "arguments": arguments,
                "result_summary": _summary(result),
                "_result": result,
            }
        )

    def public_calls(self) -> list[dict[str, Any]]:
        return [
            {key: value for key, value in call.items() if key != "_result"}
            for call in self.calls
        ]

    def results(self, name: str | None = None) -> list[dict[str, Any]]:
        return [
            call["_result"]
            for call in self.calls
            if name is None or call["name"] == name
        ]


def search_sops_impl(
    knowledge: KnowledgeBase, query: str, sop_id: str | None = None
) -> dict[str, Any]:
    if not isinstance(query, str) or not query.strip():
        return {"status": "no_match", "sections": [], "message": "A non-empty query is required."}
    requested_ids = knowledge.requested_sop_ids(query)
    if len(requested_ids) > 1:
        return {"status": "no_match", "sections": [], "message": "Specify exactly one SOP."}
    requested_id = knowledge.requested_sop_id(query) or sop_id
    if requested_id and not re.fullmatch(r"SOP-\d{3}", requested_id, re.IGNORECASE):
        return {"status": "no_match", "sections": [], "message": "Invalid SOP identifier."}
    sections = knowledge.search(query.strip(), requested_id)
    if not sections:
        return {
            "status": "no_match",
            "sections": [],
            "message": f"No matching section found{f' for {requested_id}' if requested_id else ''}.",
        }
    public_sections = []
    for section in sections:
        item = section.public()
        item["criteria"] = [
            {
                "id": criterion["id"],
                "parameter": criterion["parameter"],
                "context": criterion["context"],
                "unit": criterion["unit"],
            }
            for criterion in knowledge.criteria
            if criterion["sop_id"] == section.sop_id
            and criterion["revision"] == section.revision
            and criterion["section"] == section.section
        ]
        public_sections.append(item)
    return {"status": "found", "sections": public_sections}


def _measurements(query: str, criterion: dict[str, Any]) -> dict[int, tuple[Decimal, str]]:
    """Capture explicit readings by position so repeat readings stay distinct."""
    return {
        position: (Decimal(match["number"]), query[match.end():].lstrip())
        for position, match in measurement_matches(query, criterion["aliases"]).items()
    }


def _unit_matches(unit: str, criterion: dict[str, Any], suffix: str) -> bool:
    aliases = criterion["unit_aliases"]
    pattern = unit_pattern(aliases)
    if unit.strip() and not re.fullmatch(pattern, unit.strip(), re.I):
        return False
    if re.search(r"^(?:[,/]|\b(?:and|or|to)\b)\s*[-+]?\d", suffix, re.I):
        return False
    if re.match(pattern, suffix, re.I):
        return True
    return bool(criterion.get("unit_optional") and re.match(
        r"(?:[.,?!;](?!\d)|$|(?:measured|recorded|taken|at|for|in|and|was|is)\b)", suffix, re.I
    ))


def validate_parameter_impl(
    knowledge: KnowledgeBase,
    original_query: str,
    *,
    criterion_id: str,
    parameter: str,
    value: str | int | float,
    unit: str = "",
) -> dict[str, Any]:
    """Validate only against a criterion uniquely identified in the user query."""
    if not isinstance(original_query, str) or not original_query.strip():
        return {"status": "unknown", "message": "The original query is unavailable."}
    candidates = knowledge.select_criteria(original_query)
    if not candidates:
        missing_context = knowledge.missing_measurement_condition(original_query)
        message = (
            condition_clarification(missing_context)
            if missing_context
            else "The parameter or its required context does not identify a supported criterion."
        )
        return {"status": "unknown", "message": message}
    if len(candidates) != 1:
        return {
            "status": "unknown",
            "message": "The query matches multiple criteria; specify the SOP and procedure context.",
            "candidate_criteria": [item["id"] for item in candidates],
        }
    criterion = candidates[0]
    if criterion_id != criterion["id"]:
        return {
            "status": "unknown",
            "message": "The requested criterion does not match the criterion identified in the original query.",
        }
    if parameter.casefold() != criterion["parameter"].casefold() and not any(
        alias.casefold() == parameter.casefold() for alias in criterion["aliases"]
    ):
        return {"status": "unknown", "message": "The supplied parameter does not match the original query."}

    try:
        parsed_value = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return {"status": "unknown", "message": "Value must be a finite numeric value."}
    if not parsed_value.is_finite():
        return {"status": "unknown", "message": "Value must be a finite numeric value."}
    readings = _measurements(original_query, criterion)
    if len(readings) != 1:
        return {"status": "unknown", "message": "Specify exactly one reading for this parameter."}
    reported_value, suffix = next(iter(readings.values()))
    if parsed_value != reported_value:
        return {"status": "unknown", "message": "The value was not supplied in the original query."}
    if not _unit_matches(unit, criterion, suffix):
        return {
            "status": "unknown",
            "message": f"A compatible {criterion['unit']} unit must be present in the original query.",
        }

    lower = Decimal(criterion["lower"]) if criterion["lower"] is not None else None
    upper = Decimal(criterion["upper"]) if criterion["upper"] is not None else None
    meets_lower = (
        True
        if lower is None
        else parsed_value >= lower
        if criterion["lower_inclusive"]
        else parsed_value > lower
    )
    meets_upper = (
        True
        if upper is None
        else parsed_value <= upper
        if criterion["upper_inclusive"]
        else parsed_value < upper
    )
    outcome = "compliant" if meets_lower and meets_upper else "non_compliant"
    return {
        "status": outcome,
        "criterion_id": criterion["id"],
        "parameter": criterion["parameter"],
        "context": criterion["context"],
        "value": str(parsed_value),
        "unit": criterion["unit"],
        "lower": str(lower) if lower is not None else None,
        "upper": str(upper) if upper is not None else None,
        "lower_inclusive": criterion["lower_inclusive"],
        "upper_inclusive": criterion["upper_inclusive"],
        "result": outcome,
        "scope": criterion["scope"],
        "source": {
            "sop_id": criterion["sop_id"],
            "revision": criterion["revision"],
            "section": criterion["section"],
            "file": criterion["source_file"],
        },
    }


def build_tools(
    knowledge: KnowledgeBase, original_query: str, trace: InvocationTrace
) -> list[Any]:
    @tool
    def search_sops(query: str, sop_id: str = "") -> dict[str, Any]:
        """Search local SOP sections. Use an exact SOP ID filter when the user names one."""
        # Bind retrieval to the user's original request; model-supplied rewritten
        # arguments cannot broaden the scope or fabricate a different SOP ID.
        trace.ensure_capacity()
        requested_id = knowledge.requested_sop_id(original_query)
        result = search_sops_impl(knowledge, original_query, requested_id)
        trace.record(
            "search_sops",
            {"query": "[redacted]", "sop_id": requested_id},
            result,
        )
        return result

    @tool
    def validate_parameter(
        criterion_id: str,
        parameter: str,
        value: str,
        unit: str = "",
    ) -> dict[str, Any]:
        """Check a query-supplied value against its source-reviewed acceptance criterion."""
        trace.ensure_capacity()
        retrieved = any(
            criterion["id"] == criterion_id
            for search in trace.results("search_sops")
            for section in search.get("sections", [])
            for criterion in section["criteria"]
        )
        if retrieved:
            result = validate_parameter_impl(
                knowledge,
                original_query,
                criterion_id=criterion_id,
                parameter=parameter,
                value=value,
                unit=unit,
            )
        else:
            result = {"status": "unknown", "message": "Retrieve the exact SOP criterion before validation."}
        arguments = {
            key: result.get(key, "[redacted]")
            for key in ("criterion_id", "parameter", "value", "unit")
        }
        trace.record("validate_parameter", arguments, result)
        return result

    available_tools = [search_sops]
    candidates = knowledge.select_criteria(original_query)
    if len(candidates) == 1 and len(_measurements(original_query, candidates[0])) == 1:
        available_tools.append(validate_parameter)
    return available_tools
