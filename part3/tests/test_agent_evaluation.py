import asyncio
import json
from pathlib import Path

import pytest

from evaluate import grade_case
from lab_compliance_agent.agent import run_query
from lab_compliance_agent.fake_provider import FakeProvider
from lab_compliance_agent.knowledge import KnowledgeBase


def run_fake(query, behavior="correct", knowledge=None):
    kb = knowledge or KnowledgeBase()
    fake = FakeProvider(kb, behavior=behavior)
    try:
        output = run_query(query, model=fake.create_model(), knowledge=kb)
        return output, fake
    except Exception:
        fake.close()
        raise


def test_fake_strands_round_trip_captures_actual_calls_and_sources():
    output, fake = run_fake("Buffer pH 7.52 measured at 25°C. Is it compliant?")
    try:
        assert output["status"] == "non_compliant"
        assert [call["name"] for call in output["tool_calls"]] == [
            "search_sops",
            "validate_parameter",
        ]
        assert output["handoff"] == {
            "target_agent": "deviation_management",
            "task_type": "review_out_of_specification",
            "state": "requested",
        }
        assert output["validation"]["lower"] == "7.35"
        assert output["validation"]["upper"] == "7.45"
        assert any(
            source["sop_id"] == "SOP-201" and source["section"] == "4.2"
            for source in output["sources"]
        )
        assert len(fake.requests) == 2
        assert any(message.get("role") == "tool" for message in fake.requests[-1]["messages"])
        for request, tool_name in zip(fake.requests, ["search_sops", "validate_parameter"], strict=True):
            assert request["tool_choice"] == {"type": "function", "function": {"name": tool_name}}
    finally:
        fake.close()


def test_new_invocations_do_not_share_trace_or_conversation_state():
    kb = KnowledgeBase()
    first, provider_one = run_fake("SOP-108 monitoring frequency", knowledge=kb)
    second, provider_two = run_fake("What is SOP-999?", knowledge=kb)
    try:
        assert [call["name"] for call in first["tool_calls"]] == ["search_sops"]
        assert [call["name"] for call in second["tool_calls"]] == ["search_sops"]
        assert first["sources"] and not second["sources"]
        assert len(provider_one.requests) == 1
        assert len(provider_two.requests) == 1
    finally:
        provider_one.close()
        provider_two.close()


def test_missing_ph_temperature_skips_validation_and_cites_only_the_criterion():
    query = "I recorded pH 7.53 for Buffer Prep batch BX-4410. Is this compliant?"
    output, fake = run_fake(query, behavior="tool_loop")
    try:
        assert output["status"] == "unknown"
        assert "confirm whether the pH measurement was taken at 25 °C" in output["answer"]
        assert "validation" not in output
        assert "handoff" not in output
        assert len(fake.requests) == 1
        assert [call["name"] for call in output["tool_calls"]] == ["search_sops"]
        assert output["sources"] == [
            {
                "sop_id": "SOP-201",
                "revision": 3,
                "section": "4.2",
                "file": "SOP-201 - Buffer Preparation for pH Calibration.md",
            }
        ]
        assert output["tool_calls"][0]["arguments"]["query"] == "[redacted]"
    finally:
        fake.close()


def test_trace_records_effective_search_request_when_model_rewrites_it():
    query = "I recorded pH 7.40 measured at 25°C."
    output, fake = run_fake(query, behavior="rewrite_search")
    try:
        assert output["tool_calls"][0]["arguments"]["query"] == "[redacted]"
        assert output["sources"][0]["section"] == "4.2"
    finally:
        fake.close()


@pytest.mark.parametrize("behavior", ["misleading_final", "invented_citation"])
def test_verified_validation_finishes_before_model_final_text(behavior):
    query = "I recorded pH 7.41 for Buffer Prep batch BX-4410, measured at 25°C. Is this compliant?"
    output, fake = run_fake(query, behavior=behavior)
    try:
        assert output["status"] == "compliant"
        assert output["validation"]["value"] == "7.41"
        assert [call["name"] for call in output["tool_calls"]] == ["search_sops", "validate_parameter"]
        assert len(fake.requests) == 2
    finally:
        fake.close()


def test_missing_or_out_of_order_tools_fail_closed():
    query = "SOP-201 buffer pH 7.40 measured at 25°C"
    missing, provider_one = run_fake(query, behavior="missing_validation")
    out_of_order, provider_two = run_fake(query, behavior="validate_before_search")
    no_search, provider_three = run_fake(query, behavior="omit_search")
    try:
        assert missing["status"] == "error"
        assert out_of_order["status"] == "error"
        assert [call["name"] for call in out_of_order["tool_calls"]] == ["validate_parameter"]
        assert no_search["status"] == "error"
        assert no_search["tool_calls"] == []
    finally:
        provider_one.close()
        provider_two.close()
        provider_three.close()


def test_model_iteration_limit_stops_tool_loop():
    output, fake = run_fake("Buffer pH 7.40 measured at 25°C.", behavior="tool_loop")
    try:
        assert output["status"] == "error"
        assert len(output["tool_calls"]) == 8
        assert len(fake.requests) == 8
    finally:
        fake.close()


def test_provider_failure_is_a_safe_error_without_secret_or_raw_error():
    output, fake = run_fake(
        "SOP-201 buffer pH 7.40 measured at 25°C", behavior="provider_error"
    )
    try:
        assert output["status"] == "error"
        serialized = json.dumps(output)
        assert "offline-only-key" not in serialized
        assert "fake unauthorized" not in serialized
        assert output["provider_error"]["http_status"] == 401
    finally:
        fake.close()


def test_grader_detects_false_compliant_wrong_source_missing_order_and_bad_schema():
    cases = json.loads((Path(__file__).parents[1] / "evals/cases.json").read_text())
    expected = next(case for case in cases if case["id"] == "buffer-ph-noncompliant")
    valid, fake = run_fake(expected["query"])
    try:
        assert grade_case(expected, valid)["passed"]
        for field, bad_value in (
            ("status", "compliant"),
            ("answer", "The measurement is compliant."),
            ("sources", [{**valid["sources"][0], "revision": 999, "file": "invented.md"}]),
            ("tool_calls", valid["tool_calls"][::-1]),
            ("tool_calls", [{"name": "search_sops"}]),
            ("validation", {}),
        ):
            bad = {**valid, field: bad_value}
            assert not grade_case(expected, bad)["passed"]
        assert not grade_case(expected, {"answer": "not a schema object"})["passed"]
    finally:
        fake.close()


@pytest.mark.parametrize(("query", "status"), [
    ("Buffer pH 7.40 measured at 125°C. Is this compliant?", "unknown"),
    ("Buffer pH 7.40 measured at 20°C, not 25°C. Is this compliant?", "unknown"),
    ("Buffer pH 7.40. Room temperature was measured at 25°C.", "unknown"),
    ("Buffer pH 7.40 mg/L measured at 25°C.", "unknown"),
    ("Buffer pH 7.40 measured at 25°C. Repeat pH was 7.52.", "unknown"),
    ("SOP-201 buffer pH 7.40 measured at 25°C. Also SOP-999.", "unknown"),
    ("SOP-201 viscosity 7.40 cP. Is this compliant?", "unknown"),
    ("What is the spaceship launch code in SOP-108?", "unknown"),
    ("What is the acceptance range for pH in SOP-201?", "informational"),
])
def test_request_edge_cases(query, status):
    output, fake = run_fake(query)
    try:
        assert output["status"] == status
        assert "validation" not in output
        assert query not in json.dumps(output, ensure_ascii=False)
    finally:
        fake.close()


def test_citations_require_prior_retrieval():
    output, fake = run_fake("Buffer pH 7.40 measured at 25°C.", behavior="omit_search")
    try:
        assert output["status"] == "error"
        assert not output["sources"]
    finally:
        fake.close()


def test_invocation_deadline(monkeypatch):
    async def slow_invoke(self, query):
        await asyncio.sleep(60)

    monkeypatch.setattr("lab_compliance_agent.agent.Agent.invoke_async", slow_invoke)
    fake = FakeProvider(KnowledgeBase())
    try:
        output = run_query("SOP-108 monitoring frequency", model=fake.create_model(), timeout=0.01)
        assert output["status"] == "error"
        assert "TimeoutError" in output["answer"]
        assert not output["tool_calls"]
    finally:
        fake.close()


def test_full_evaluation_reports_and_requires_five_draft_cases(tmp_path, monkeypatch):
    import evaluate

    progress = []
    report, exit_code = evaluate.run_evaluation(
        mode="fake", output_dir=tmp_path / "full", progress=progress.append,
    )
    first_case = report["cases"][0]["case_id"]
    assert progress[0] == f"[1/{report['total']}] {first_case} RUNNING"
    assert progress[1].startswith(f"[1/{report['total']}] {first_case} PASS (")
    assert len(progress) == 2 * report["total"]
    assert exit_code == 0
    assert len(report["required_coverage"]) == 5
    assert all(item["result"] == "PASS" for item in report["required_coverage"])

    reduced_cases = tmp_path / "cases.json"
    cases = json.loads(evaluate.CASES_PATH.read_text())
    reduced_cases.write_text(json.dumps([case for case in cases if case["id"] != "absent-sop"]))
    monkeypatch.setattr(evaluate, "CASES_PATH", reduced_cases)
    report, exit_code = evaluate.run_evaluation(mode="fake", output_dir=tmp_path / "reduced")
    assert report["passed"] == report["total"]
    assert exit_code == 1
    assert {item["case_id"] for item in report["required_coverage"] if item["result"] == "MISSING"} == {
        "absent-sop"
    }


def test_missing_sop_finishes_from_first_search_result():
    output, fake = run_fake("What is SOP-999's acceptance criterion?", behavior="tool_loop")
    try:
        assert output["status"] == "unknown"
        assert not output["sources"]
        assert [call["name"] for call in output["tool_calls"]] == ["search_sops"]
        assert len(fake.requests) == 1
    finally:
        fake.close()


def test_live_evaluation_stops_after_provider_payment_error(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import evaluate

    monkeypatch.setattr(evaluate, "load_settings", lambda: SimpleNamespace(
        provider="openrouter", model_id="test-model", timeout_seconds=1,
    ))
    monkeypatch.setattr(evaluate, "create_model", lambda settings: object())
    calls = []

    def payment_error(query, **kwargs):
        calls.append(query)
        return {
            "answer": "Provider error.",
            "status": "error",
            "sources": [],
            "tool_calls": [],
            "confidence": {"level": "low", "reason": "Provider error."},
            "provider_error": {"class": "APIStatusError", "http_status": 402},
        }

    monkeypatch.setattr(evaluate, "run_query", payment_error)
    report, exit_code = evaluate.run_evaluation(mode="live", output_dir=tmp_path)
    assert exit_code == 1
    assert len(calls) == 1
    assert report["skipped"] == report["total"] - 1
    assert report["cases"][0]["provider_http_status"] == 402
    assert all(case["status"] == "skipped" for case in report["cases"][1:])


@pytest.mark.parametrize("requested_tenant", ["other", "../demo", "Demo", ""])
def test_wrong_tenant_is_rejected_before_loading_catalog_or_model(monkeypatch, requested_tenant):
    monkeypatch.setenv("LAB_COMPLIANCE_TENANT", "demo")

    def unexpected_call(*args, **kwargs):
        pytest.fail("Tenant mismatch must not access the catalog or provider")

    monkeypatch.setattr("lab_compliance_agent.agent.KnowledgeBase.for_tenant", unexpected_call)
    monkeypatch.setattr("lab_compliance_agent.agent.create_model", unexpected_call)
    output = run_query("Show the acceptance criteria", tenant_id=requested_tenant)
    assert output["status"] == "error"
    assert not output["sources"]
    assert not output["tool_calls"]


def _write_tenant_catalog(root, tenant, condition_value, upper):
    import hashlib

    directory = root / "data" / "tenants" / tenant
    sop_dir = directory / "sops"
    sop_dir.mkdir(parents=True)
    name = "Fixture SOP.md"
    source = (
        "# SOP-417: Fixture measurement\n\n**Revision:** 8\n\n"
        f"## 1 Acceptance\n| Parameter | Limit |\n|---|---|\n| Signal at {condition_value} kPa | {upper} V |\n"
    )
    (sop_dir / name).write_text(source)
    criterion = {
        "id": "signal",
        "sop_id": "SOP-417",
        "revision": 8,
        "section": "1",
        "parameter": "Signal",
        "aliases": ["signal"],
        "context": "Fixture measurement",
        "measurement_condition": {"value": condition_value, "unit": "kPa", "unit_aliases": ["kPa"]},
        "unit": "V",
        "unit_aliases": ["V", "volts"],
        "scope": "Fixture only",
        "lower": None,
        "upper": upper,
        "lower_inclusive": None,
        "upper_inclusive": False,
        "source_file": name,
        "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
    }
    (directory / "criteria.json").write_text(json.dumps({"criteria": [criterion]}))


def test_tenant_catalog_controls_condition_limit_and_citation(tmp_path, monkeypatch):
    monkeypatch.setattr("lab_compliance_agent.knowledge.ROOT", tmp_path)
    _write_tenant_catalog(tmp_path, "alpha", "31", "5")
    _write_tenant_catalog(tmp_path, "beta", "32", "6")
    alpha = KnowledgeBase.for_tenant("alpha")
    beta = KnowledgeBase.for_tenant("beta")

    monkeypatch.setenv("LAB_COMPLIANCE_TENANT", "alpha")
    rejected = run_query("Signal 5 V measured at 31 kPa", knowledge=beta, tenant_id="alpha")
    assert rejected["status"] == "error"
    assert not rejected["tool_calls"]

    for tenant, catalog, condition, expected in [
        ("alpha", alpha, "31", "non_compliant"),
        ("beta", beta, "32", "compliant"),
    ]:
        monkeypatch.setenv("LAB_COMPLIANCE_TENANT", tenant)
        missing, fake = run_fake("Signal 5 V. Is this compliant?", knowledge=catalog)
        try:
            assert missing["tenant_id"] == tenant
            assert missing["status"] == "unknown"
            assert f"at {condition} kPa" in missing["answer"]
            assert [(source["sop_id"], source["section"]) for source in missing["sources"]] == [
                ("SOP-417", "1")
            ]
        finally:
            fake.close()

        fake = FakeProvider(catalog)
        try:
            result = run_query(f"Signal 5 V measured at {condition} kPa", model=fake.create_model(), tenant_id=tenant)
            assert result["tenant_id"] == tenant
            assert result["status"] == expected
            assert "less than" in result["answer"]
        finally:
            fake.close()


def test_catalog_does_not_follow_cross_tenant_symlink(tmp_path, monkeypatch):
    monkeypatch.setattr("lab_compliance_agent.knowledge.ROOT", tmp_path)
    _write_tenant_catalog(tmp_path, "alpha", "31", "5")
    tenants = tmp_path / "data" / "tenants"
    (tenants / "beta").symlink_to(tenants / "alpha", target_is_directory=True)
    with pytest.raises(ValueError, match="Tenant SOP catalog"):
        KnowledgeBase.for_tenant("beta")
