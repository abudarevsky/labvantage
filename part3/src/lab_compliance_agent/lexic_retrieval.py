"""Deterministic lexical SOP retrieval."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .knowledge import SEARCH_STOP_WORDS, SOP_ID_RE, has_alias, tokens
from .retrieval import requested_sop_id, requested_sop_ids

if TYPE_CHECKING:
    from .knowledge import SOPSection


class LexicRetrieval:
    def __init__(self, sections: list[SOPSection], criteria: list[dict]):
        self.sections = sections
        self.criteria = criteria

    def search(self, query: str, sop_id: str | None = None, limit: int = 4) -> list[SOPSection]:
        requested_id = requested_sop_id(query) or sop_id
        if requested_id and not re.fullmatch(r"SOP-\d{3}", requested_id, re.IGNORECASE):
            return []
        if len(requested_sop_ids(query)) > 1:
            return []
        query_tokens = {
            term for term in tokens(SOP_ID_RE.sub("", query)) - SEARCH_STOP_WORDS
            if any(char.isalpha() for char in term)
        }
        expanded_tokens = set(query_tokens)
        query_folded = query.casefold()
        for criterion in self.criteria:
            if has_alias(query, criterion["aliases"]):
                expanded_tokens |= tokens(criterion["parameter"])
                for alias in criterion["aliases"]:
                    expanded_tokens |= tokens(alias)

        scored: list[tuple[int, str, SOPSection]] = []
        for section in self.sections:
            if requested_id and section.sop_id.casefold() != requested_id.casefold():
                continue
            haystack = f"{section.sop_id} {section.title} {section.section} {section.heading} {section.content}"
            haystack_tokens = tokens(haystack)
            overlap = len(expanded_tokens & haystack_tokens)
            score = overlap * 5
            if section.section and re.search(rf"(?:§|\bsection\s+)\s*{re.escape(section.section)}(?![\d.])", query, re.I):
                score += 12
            if section.heading.casefold() in query_folded:
                score += 20
            if any(
                criterion["sop_id"] == section.sop_id
                and criterion["revision"] == section.revision
                and criterion["section"] == section.section
                and has_alias(query, criterion["aliases"])
                for criterion in self.criteria
            ):
                score += 40
            if score:
                scored.append((score, section.sop_id + section.section, section))
        scored.sort(key=lambda item: (-item[0], item[1], item[2].heading.casefold()))
        return [section for _, _, section in scored[:limit]]

