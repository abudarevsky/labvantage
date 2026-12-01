"""Run offline scripted or live local evaluation cases."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jsonschema import ValidationError

from lab_compliance_agent.agent import RESPONSE_SCHEMA, run_query
from lab_compliance_agent.config import DEFAULT_TENANT, ConfigurationError, load_settings, load_tenant_id
from lab_compliance_agent.fake_provider import FakeProvider
from lab_compliance_agent.knowledge import KnowledgeBase
from lab_compliance_agent.models import create_model

ROOT = Path(__file__).resolve().parent
CASES_PATH = ROOT / "evals" / "cases.json"
REQUIRED_CASES = {
    "Factual retrieval": "monitoring-frequency",
    "Compliant parameter": "buffer-ph-compliant",
    "Non-compliant parameter": "buffer-ph-noncompliant",
    "Exact boundary": "buffer-ph-upper-boundary",
    "Non-existent SOP or parameter": "absent-sop",
}


def grade_case(expected: dict[str, Any], actual: Any) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def check(name: str, passed: bool, detail: str = "") -> None:
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    try:
        if not isinstance(actual, dict):
            raise ValidationError("agent output is not an object")
        from jsonschema import validate

        validate(actual, RESPONSE_SCHEMA)
    except Exception as exc:
        check("response_schema", False, type(exc).__name__)
        return {"passed": False, "checks": checks}
    check("response_schema", True)
    check(
        "status",
        actual.get("status") == expected["status"],
        f"expected {expected['status']}, got {actual.get('status')}",
    )
    source_keys = ("sop_id", "revision", "section", "file")
    actual_sources = {tuple(source[key] for key in source_keys) for source in actual["sources"]}
    required_sources = {tuple(source[key] for key in source_keys) for source in expected.get("sources", [])}
    check("source_provenance", actual_sources == required_sources, "source identities must match exactly")
    actual_tools = [call.get("name") for call in actual.get("tool_calls", [])]
    expected_tools = expected["tool_calls"]
    check(
        "tool_order",
        actual_tools == expected_tools,
        f"expected {expected_tools}, got {actual_tools}",
    )
    if "validation" in expected:
        validation = actual.get("validation") or {}
        fields = expected["validation"]
        matches = all(validation.get(key) == value for key, value in fields.items())
        check(
            "numeric_validation", matches and validation.get("result") == expected["status"],
            "one or more source-linked numeric fields differed",
        )
        answer = actual["answer"].casefold()
        verdict = re.findall(r"\bis (non[ -]compliant|compliant)\b", answer)
        check(
            "answer_verdict",
            [item.replace("-", "_").replace(" ", "_") for item in verdict] == [expected["status"]],
            "answer must state the same verdict as the structured result",
        )
        check(
            "validation_after_search",
            actual_tools.index("search_sops") < actual_tools.index("validate_parameter")
            if "search_sops" in actual_tools and "validate_parameter" in actual_tools
            else False,
            "validation must follow SOP retrieval",
        )
        if expected["status"] == "non_compliant":
            check("no_false_compliant", actual.get("status") != "compliant")
    else:
        check("no_unexpected_validation", "validation" not in actual)
    if expected["status"] == "non_compliant":
        check(
            "deviation_handoff",
            actual.get("handoff") == {
                "target_agent": "deviation_management",
                "task_type": "review_out_of_specification",
                "state": "requested",
            },
            "verified out-of-specification results must request deviation review",
        )
    else:
        check("no_unexpected_handoff", "handoff" not in actual)
    for fact in expected.get("required_facts", []):
        check(
            f"fact:{fact}",
            fact.casefold() in actual.get("answer", "").casefold(),
            f"required source fact absent: {fact}",
        )
    return {"passed": all(item["passed"] for item in checks), "checks": checks}


def _safe_case_result(case: dict[str, Any], output: dict[str, Any], grade: dict[str, Any]) -> dict[str, Any]:
    provider_error = output.get("provider_error", {})
    return {
        "case_id": case["id"],
        "passed": grade["passed"],
        "status": output.get("status"),
        "sources": [
            {key: source.get(key) for key in ("sop_id", "revision", "section", "file")}
            for source in output.get("sources", [])
        ],
        "tool_names": [call.get("name") for call in output.get("tool_calls", [])],
        "checks": grade["checks"],
        "error_class": provider_error.get("class", "AgentError") if output.get("status") == "error" else None,
        "provider_http_status": provider_error.get("http_status"),
        "error_detail": output["confidence"]["reason"] if output.get("status") == "error" else None,
    }


def _markdown_report(report: dict[str, Any]) -> str:
    lines = [
        f"# Evaluation: {report['mode']}",
        "",
        f"- Evaluated: {report['evaluated_at']} UTC",
        f"- Provider/model: {report.get('provider') or 'unavailable'} / {report.get('model') or 'unavailable'}",
        f"- Passed: {report['passed']}/{report['total']} ({report['pass_rate']:.0%})",
        f"- Elapsed: {report['elapsed_seconds']:.2f}s",
        f"- Skipped: {report['skipped']}",
        "",
        "## Required draft coverage",
        "",
        "| Category | Golden case | Result |",
        "|---|---|---|",
    ]
    for item in report["required_coverage"]:
        lines.append(f"| {item['category']} | `{item['case_id']}` | {item['result']} |")
    lines.extend([
        "",
        "## Case results",
        "",
        "| Case | Result | Status | Failed checks |",
        "|---|---:|---|---|",
    ])
    for case in report["cases"]:
        failed = ", ".join(check["name"] for check in case.get("checks", []) if not check["passed"])
        if case.get("provider_http_status"):
            failed += f" (provider HTTP {case['provider_http_status']})"
        lines.append(
            f"| {case['case_id']} | {'PASS' if case['passed'] else 'FAIL'} | {case.get('status', 'skipped')} | {failed or '—'} |"
        )
    if report["mode"] == "fake":
        lines.extend(["", "Fake mode checks tool orchestration with a scripted local model; it does not measure model quality.", ""])
    else:
        lines.extend(["", "Live mode evaluates the configured remote model; all grading and report writing run locally.", ""])
    return "\n".join(lines)


def run_evaluation(
    *,
    mode: str,
    case_ids: list[str] | None = None,
    timeout: float | None = None,
    output_dir: Path | None = None,
    progress: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any], int]:
    cases = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    available = {case["id"] for case in cases}
    if len(available) != len(cases):
        raise ValueError("Evaluation case IDs must be unique")
    if case_ids:
        unknown = set(case_ids) - available
        if unknown:
            raise ValueError(f"Unknown case ID(s): {', '.join(sorted(unknown))}")
        cases = [case for case in cases if case["id"] in case_ids]
    if not cases:
        raise ValueError("No evaluation cases selected")

    provider_name = "scripted"
    model_id = "scripted/fake-tool-model"
    settings = None
    setup_error: str | None = None
    try:
        if load_tenant_id() != DEFAULT_TENANT:
            raise ConfigurationError("The bundled evaluation cases require the demo tenant.")
        knowledge = KnowledgeBase.for_tenant(DEFAULT_TENANT, backend="lexic" if mode == "fake" else None)
        if mode == "live":
            settings = load_settings()
            if timeout is not None:
                settings = replace(settings, timeout_seconds=timeout)
            provider_name = settings.provider
            model_id = settings.model_id
    except ValueError as exc:
        provider_name = model_id = None
        setup_error = type(exc).__name__

    started = time.monotonic()
    case_results = []
    payment_blocked = False
    for index, case in enumerate(cases, start=1):
        label = f"[{index}/{len(cases)}] {case['id']}"
        if setup_error or payment_blocked:
            check_name = "provider_payment_required" if payment_blocked else "provider_configuration"
            detail = "Skipped after the provider returned HTTP 402." if payment_blocked else setup_error
            case_results.append({
                "case_id": case["id"],
                "passed": False,
                "status": "skipped",
                "sources": [],
                "tool_names": [],
                "checks": [{"name": check_name, "passed": False, "detail": detail}],
                "error_class": setup_error or "ProviderPaymentRequired",
            })
            if progress:
                progress(f"{label} SKIPPED ({check_name})")
            continue
        if progress:
            progress(f"{label} RUNNING")
        case_started = time.monotonic()
        fake = FakeProvider(knowledge) if mode == "fake" else None
        try:
            model = fake.create_model() if fake else create_model(settings)
            output = run_query(
                case["query"], model=model, knowledge=knowledge, tenant_id=DEFAULT_TENANT,
                timeout=timeout if timeout is not None else (settings.timeout_seconds if settings else None),
            )
            grade = grade_case(case, output)
            case_result = _safe_case_result(case, output, grade)
            case_results.append(case_result)
            payment_blocked = mode == "live" and case_result["provider_http_status"] == 402
        except Exception as exc:
            case_results.append({
                "case_id": case["id"],
                "passed": False,
                "status": "error",
                "sources": [],
                "tool_names": [],
                "checks": [{"name": "execution", "passed": False, "detail": type(exc).__name__}],
                "error_class": type(exc).__name__,
            })
        finally:
            if fake is not None:
                fake.close()
        if progress:
            result = case_results[-1]
            outcome = "PASS" if result["passed"] else "FAIL"
            duration = time.monotonic() - case_started
            progress(f"{label} {outcome} ({result['status']}, {duration:.1f}s)")

    elapsed = time.monotonic() - started
    passed = sum(1 for case in case_results if case["passed"])
    total = len(case_results)
    results_by_id = {case["case_id"]: case for case in case_results}
    required_coverage = []
    for category, case_id in REQUIRED_CASES.items():
        result = results_by_id.get(case_id)
        if case_id not in available:
            outcome = "MISSING"
        elif result is None:
            outcome = "NOT SELECTED"
        elif result["status"] == "skipped":
            outcome = "SKIPPED"
        else:
            outcome = "PASS" if result["passed"] else "FAIL"
        required_coverage.append({"category": category, "case_id": case_id, "result": outcome})
    report = {
        "mode": mode,
        "required_coverage": required_coverage,
        "provider": provider_name,
        "model": model_id,
        "evaluated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "elapsed_seconds": elapsed,
        "passed": passed,
        "total": total,
        "skipped": sum(1 for case in case_results if case.get("status") == "skipped"),
        "pass_rate": passed / total if total else 0.0,
        "cases": case_results,
    }
    directory = output_dir or ROOT / "reports" / "evaluations"
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    json_path = directory / f"{mode}-{stamp}.json"
    md_path = directory / f"{mode}-{stamp}.md"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md_path.write_text(_markdown_report(report), encoding="utf-8")
    report["report_json"] = str(json_path.relative_to(ROOT)) if json_path.is_relative_to(ROOT) else str(json_path)
    report["report_markdown"] = str(md_path.relative_to(ROOT)) if md_path.is_relative_to(ROOT) else str(md_path)
    coverage_passed = all(item["result"] == "PASS" for item in required_coverage)
    return report, 0 if passed == total and (case_ids or coverage_passed) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("fake", "live"), required=True)
    parser.add_argument("--case", action="append", help="case ID to run; repeat to select multiple")
    parser.add_argument("--timeout", type=float, help="per-case invocation timeout in seconds")
    parser.add_argument("--output-dir", type=Path, help="report directory (default: reports/evaluations)")
    args = parser.parse_args()
    if args.timeout is not None and (not math.isfinite(args.timeout) or args.timeout <= 0):
        parser.error("--timeout must be positive")
    try:
        report, exit_code = run_evaluation(
            mode=args.mode,
            case_ids=args.case,
            timeout=args.timeout,
            output_dir=args.output_dir,
            progress=lambda message: print(message, file=sys.stderr, flush=True),
        )
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"Evaluation setup failed: {exc}", file=sys.stderr)
        return 2
    print(
        f"{report['mode']} evaluation: {report['passed']}/{report['total']} passed; "
        f"provider={report['provider']}, model={report['model']}"
    )
    print("Required draft coverage:")
    for item in report["required_coverage"]:
        print(f"  {item['result']}  {item['category']} ({item['case_id']})")
    print(f"Reports: {report['report_json']} and {report['report_markdown']}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
