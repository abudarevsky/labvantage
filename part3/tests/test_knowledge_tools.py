import shutil

import pytest

from lab_compliance_agent.knowledge import SOP_DIR, KnowledgeBase
from lab_compliance_agent.tools import search_sops_impl, validate_parameter_impl


@pytest.fixture
def knowledge():
    return KnowledgeBase()


def test_parser_preserves_nested_section_provenance(knowledge):
    section = next(
        item
        for item in knowledge.sections
        if item.sop_id == "SOP-201" and item.section == "4.2"
    )
    assert section.revision == 3
    assert section.heading == "Acceptance Criteria"
    assert "7.35 – 7.45" in section.content
    assert section.file.startswith("SOP-201")


def test_lexical_retrieval_and_strict_sop_filter(knowledge):
    results = search_sops_impl(knowledge, "SOP-108 monitoring frequency")
    assert results["status"] == "found"
    assert all(section["sop_id"] == "SOP-108" for section in results["sections"])
    assert any(section["section"] == "4" for section in results["sections"])

    absent = search_sops_impl(knowledge, "SOP-999 acceptance criterion", "SOP-999")
    assert absent == {
        "status": "no_match",
        "sections": [],
        "message": "No matching section found for SOP-999.",
    }


def test_catalog_is_reused_after_sop_changes_until_deleted(tmp_path):
    sop_copy = tmp_path / "sops"
    sop_copy.mkdir()
    for source in SOP_DIR.glob("*.md"):
        shutil.copyfile(source, sop_copy / source.name)
    changed = next(sop_copy.glob("SOP-201*.md"))
    original = changed.read_text(encoding="utf-8")
    catalog = tmp_path / "criteria.json"
    initial = KnowledgeBase(sop_copy, catalog)
    assert len(initial.criteria) == 13
    saved = catalog.read_bytes()
    catalog.unlink()
    assert KnowledgeBase(sop_copy, catalog).criteria == initial.criteria
    assert catalog.read_bytes() == saved
    changed.write_text(original.replace("7.35 – 7.45", "7.35 – 7.48"), encoding="utf-8")
    assert KnowledgeBase(sop_copy, catalog).criteria == initial.criteria
    assert catalog.read_bytes() == saved
    catalog.unlink()
    refreshed = KnowledgeBase(sop_copy, catalog)
    query = "Buffer pH 7.47 measured at 25°C"
    old, = initial.select_criteria(query)
    new, = refreshed.select_criteria(query)
    assert (old["upper"], new["upper"]) == ("7.45", "7.48")
    assert old["source_sha256"] != new["source_sha256"]
    assert old["id"] == new["id"]

    changed.write_text(original.replace("pH (at 25°C)", "pH"), encoding="utf-8")
    catalog.unlink()
    updated, = KnowledgeBase(sop_copy, catalog).select_criteria(query)
    assert "measurement_condition" not in updated


def test_new_sop_generates_criteria_without_metadata(tmp_path, monkeypatch):
    (tmp_path / "new.md").write_text(
        "# SOP-777: Example SOP\n**Revision:** 2\n## 1. Acceptance\n"
        "| Parameter | Acceptable Range | Unit |\n| --- | --- | --- |\n"
        "| Signal | < 5 | V |\n| Appearance | Clear | - |\n",
        encoding="utf-8",
    )
    catalog = tmp_path / "criteria.json"
    kb = KnowledgeBase(tmp_path, catalog)
    stored = catalog.read_bytes()
    with monkeypatch.context() as cached:
        def unexpected_compile(*args):
            pytest.fail("The unchanged corpus should reuse its criteria catalog")

        cached.setattr("lab_compliance_agent.knowledge.compile_criteria", unexpected_compile)
        assert KnowledgeBase(tmp_path, catalog).criteria == kb.criteria
    assert catalog.read_bytes() == stored

    catalog.unlink()
    assert KnowledgeBase(tmp_path, catalog).criteria == kb.criteria
    assert catalog.read_bytes() == stored
    criterion, = kb.criteria
    assert (criterion["id"], criterion["upper"], criterion["upper_inclusive"]) == (
        "SOP-777-r2-1-signal", "5", False,
    )
    result = validate_parameter_impl(
        kb, "SOP-777 Signal 5 V", criterion_id=criterion["id"], parameter="Signal", value="5", unit="V",
    )
    assert result["status"] == "non_compliant"
    (tmp_path / "new.md").unlink()
    assert KnowledgeBase(tmp_path, catalog).criteria == kb.criteria
    catalog.unlink()
    assert KnowledgeBase(tmp_path, catalog).criteria == []
    assert catalog.read_bytes() != stored


@pytest.mark.parametrize(
    "query, criterion_id, parameter, value, unit, expected",
    [
        ("Buffer pH 7.40 measured at 25°C", "SOP-201-r3-4.2-ph-25c", "pH", "7.40", "", "compliant"),
        ("Buffer pH 7.35 measured at 25°C", "SOP-201-r3-4.2-ph-25c", "pH", "7.35", "-", "compliant"),
        ("Buffer pH 7.45 measured at 25°C", "SOP-201-r3-4.2-ph-25c", "pH", "7.45", "", "compliant"),
        ("Buffer pH 7.4501 measured at 25°C", "SOP-201-r3-4.2-ph-25c", "pH", "7.4501", "", "non_compliant"),
        ("SOP-305 HPLC resolution 2.0", "SOP-305-r5-3.2-usp-resolution-adjacent", "USP resolution (adjacent)", "2.0", "-", "compliant"),
        ("SOP-305 HPLC resolution 1.99", "SOP-305-r5-3.2-usp-resolution-adjacent", "USP resolution (adjacent)", "1.99", "", "non_compliant"),
        ("SOP-305 HPLC retention time RSD 1.0%", "SOP-305-r5-3.2-retention-time-rsd", "Retention time RSD", "1.0", "%", "compliant"),
        ("SOP-108 Freezer temperature -24.9°C", "SOP-108-r2-3.3-temperature", "Temperature", "-24.9", "°C", "compliant"),
    ],
)
def test_decimal_bounds_and_one_sided_limits(knowledge, query, criterion_id, parameter, value, unit, expected):
    result = validate_parameter_impl(
        knowledge,
        query,
        criterion_id=criterion_id,
        parameter=parameter,
        value=value,
        unit=unit,
    )
    assert result["status"] == expected
    if criterion_id.endswith("resolution-adjacent"):
        assert result["lower"] == "2.0" and result["upper"] is None
        assert result["lower_inclusive"] is True and result["upper_inclusive"] is None


def test_freezer_outside_and_negative_boundary(knowledge):
    result = validate_parameter_impl(
        knowledge,
        "SOP-108 freezer temperature -25.0 °C",
        criterion_id="SOP-108-r2-3.3-temperature",
        parameter="temperature",
        value="-25.0",
        unit="°C",
    )
    assert result["status"] == "compliant"
    outside = validate_parameter_impl(
        knowledge,
        "SOP-108 freezer temperature -25.01 °C",
        criterion_id="SOP-108-r2-3.3-temperature",
        parameter="temperature",
        value="-25.01",
        unit="°C",
    )
    assert outside["status"] == "non_compliant"


def test_missing_context_unknown_parameter_bad_unit_and_forged_value(knowledge):
    no_pH_context = validate_parameter_impl(
        knowledge,
        "Buffer pH 7.40",
        criterion_id="SOP-201-r3-4.2-ph-25c",
        parameter="pH",
        value="7.40",
    )
    assert no_pH_context["status"] == "unknown"
    assert "25 °C" in no_pH_context["message"]

    ambiguous = validate_parameter_impl(
        knowledge,
        "Temperature 24 °C, SOP-108",
        criterion_id="SOP-108-r2-3.1-temperature",
        parameter="Temperature",
        value="24",
        unit="°C",
    )
    assert ambiguous["status"] == "unknown"

    wrong_unit = validate_parameter_impl(
        knowledge,
        "SOP-108 refrigerator temperature 40°F",
        criterion_id="SOP-108-r2-3.2-temperature",
        parameter="Temperature",
        value="40",
        unit="°F",
    )
    assert wrong_unit["status"] == "unknown"

    forged = validate_parameter_impl(
        knowledge,
        "SOP-108 refrigerator temperature 8°C",
        criterion_id="SOP-108-r2-3.2-temperature",
        parameter="Temperature",
        value="7",
        unit="°C",
    )
    assert forged["status"] == "unknown"

    context_value_forgery = validate_parameter_impl(
        knowledge,
        "Buffer pH 7.40 measured at 25°C",
        criterion_id="SOP-201-r3-4.2-ph-25c",
        parameter="pH",
        value="25",
    )
    assert context_value_forgery["status"] == "unknown"

    unit_from_other_measurement = validate_parameter_impl(
        knowledge,
        "SOP-108 refrigerator temperature 8°F; a different room is 25°C",
        criterion_id="SOP-108-r2-3.2-temperature",
        parameter="Temperature",
        value="8",
        unit="°C",
    )
    assert unit_from_other_measurement["status"] == "unknown"


def test_unknown_criterion_and_nonfinite_numbers_fail_closed(knowledge):
    unknown = validate_parameter_impl(
        knowledge,
        "SOP-201 unknown parameter 7",
        criterion_id="fabricated",
        parameter="unknown parameter",
        value="7",
    )
    assert unknown["status"] == "unknown"
    nonfinite = validate_parameter_impl(
        knowledge,
        "Buffer pH NaN measured at 25°C",
        criterion_id="SOP-201-r3-4.2-ph-25c",
        parameter="pH",
        value="NaN",
    )
    assert nonfinite["status"] == "unknown"
