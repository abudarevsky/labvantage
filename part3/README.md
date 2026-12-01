# Lab Compliance Agent

A local Python prototype for searching the supplied laboratory SOPs and checking supported numeric acceptance criteria. Processing, retrieval, validation, and evaluation run locally. Model inference is remote. This prototype is not a validated GxP system and does not verify source records or instrument measurements.

## Setup

Requirements: Python 3.11–3.13 and [`uv`](https://docs.astral.sh/uv/).

```sh
uv sync --locked --group dev
cp .env.example .env
# Edit .env with a supported model ID and one provider key.
```

The lockfile currently pins Strands 1.68.0. The model factory caps each turn at 1,024 output tokens. For OpenRouter, reasoning is disabled on the Chat Completions route so multi-turn tool calls do not produce unsupported reasoning-content warnings. `.env` is read from the project root and ignored by Git; process environment variables take precedence.

### OpenRouter

```dotenv
MODEL_PROVIDER=openrouter
MODEL_ID=provider/model-id
OPENROUTER_API_KEY=your-key
# Defaults to https://openrouter.ai/api/v1
```

### Bedrock Mantle

```dotenv
MODEL_PROVIDER=bedrock_mantle
MODEL_ID=provider/model-id
MantleApiKey=your-key
# Set the complete model-specific endpoint. Common paths are /v1 or /openai/v1.
MODEL_BASE_URL=https://bedrock-mantle.us-east-1.api.aws/v1
```

`MODEL_ID` must be chosen for the selected provider and support OpenAI Chat Completions tool calls. There is no assumed model default. For Mantle, use the endpoint path required by that model. Optional settings are `MODEL_TIMEOUT_SECONDS` (default 30) and `MODEL_MAX_RETRIES` (default 2, range 0–5). `MODEL_API_KEY` is accepted as a migration fallback; the provider-specific key takes precedence.

SOP text and questions are sent to the selected provider during inference. Do not use real personal, batch, or other sensitive data. Provider use may incur charges and is subject to provider account, model, and retention policies. No AWS resources are provisioned by this project.

## Run

The live smoke makes one request and requires the model to call a trivial echo tool:

```sh
uv run python -m lab_compliance_agent.smoke
```

The CLI prints one JSON object to stdout:

```sh
uv run lab-compliance --tenant demo --query "What is the monitoring frequency in SOP-108?"
uv run lab-compliance --tenant demo --query "Buffer pH 7.40 measured at 25°C. Is it compliant?"
uv run lab-compliance --tenant demo --query "Buffer Prep batch BX-4410 pH 7.52 measured at 25°C. Is it compliant?"
uv run lab-compliance --tenant demo --query "Temperature 24°C with no location or procedure. Is it compliant?"
```

Exit code `0` means the CLI returned a structured result and includes `non_compliant` and `unknown`. Exit code `1` indicates a model or runtime error. Exit code `2` indicates invalid command-line arguments.

## Tenant scope

Set `LAB_COMPLIANCE_TENANT` in the process environment or its trusted `.env` file. The default `demo` tenant uses the bundled `data/sops/` and `data/criteria.json`. Provision other tenants under `data/tenants/<tenant-id>/`, each with its own `sops/` and generated `criteria.json`. Tenant IDs use lowercase letters, digits, hyphens, or underscores.

Pass the required `--tenant <tenant-id>` parameter to assert the intended tenant. The CLI rejects a mismatch before opening a catalog or invoking the model. A missing tenant catalog fails closed. Successful invocations include `tenant_id` in their audit response.

```sh
LAB_COMPLIANCE_TENANT=demo uv run lab-compliance --tenant demo --query "What is the monitoring frequency in SOP-108?"
```

The response includes `"tenant_id": "demo"` and the supporting SOP citation. With the same configured tenant, the following request returns `status: error` with empty `sources` and `tool_calls`:

```sh
LAB_COMPLIANCE_TENANT=demo uv run lab-compliance --tenant other --query "What is the monitoring frequency in SOP-108?"
```

This is process-level scoping for the local CLI. Keep deployment configuration and catalog directories trusted. A service that exposes the agent to multiple users must bind tenant scope to authenticated identity before invoking it. The bundled evaluation cases target the demo tenant.

## Retrieval and validation design

`search_sops` defaults to OpenRouter embeddings (`SOP_EMBEDDING_MODEL=openai/text-embedding-3-small`). It ranks chunks across the active tenant's SOPs with cosine similarity and filters explicit SOP and section references before ranking. SOP IDs act as filters and are removed from the query text before embedding. Markdown headings define citation boundaries. Longer sections are split along paragraph and line boundaries, with short tables and lists kept together.

Each semantic lookup reads vectors only for eligible chunks and batch-embeds cache misses. DiskCache stores their vectors under `data/sops/.embeddings/demo/` for the demo tenant and under `data/tenants/<tenant>/sops/.embeddings/<tenant>/` for other tenants. The model and exact chunk text determine cache identity, so unchanged chunks are reused across restarts. The active catalog controls what can be returned. Each semantic query requires `OPENROUTER_API_KEY`, even when the chat model uses Bedrock. Numeric validation still uses source-linked criteria.

Set `SOP_RETRIEVAL_BACKEND=lexic` to select the original offline retrieval. Fake evaluation uses lexical retrieval explicitly. Semantic results use an initial cosine cutoff of 0.30 for questions without an explicit section reference.

## Validation index

`criteria.json` is a tenant-specific index of numeric acceptance rules derived from SOPs. Each rule records the parameter, aliases, units, applicable context and measurement conditions, numeric bounds and whether the endpoints are inclusive, and the source SOP ID, revision, section, and file hash. For example, the buffer pH rule records an inclusive range of **7.35–7.45 at 25 °C** from SOP-201 revision 3, §4.2.

Both retrieval backends return SOP evidence. The `validate_parameter` tool uses the same criteria index with either backend. It resolves a single applicable rule against the original question and compares the reported value with its bounds using `Decimal`.

### Demo generation and testing

At startup, the app looks for `criteria.json` beside the active tenant's `sops/` directory. When the file is absent, the first SOP scan generates and saves it. Subsequent runs reuse the saved list. SOP changes leave it in place. Delete the file to regenerate it on the next run.

For the bundled demo, a deterministic parser extracts numeric ranges and one-sided comparisons from Markdown acceptance tables. It reads conditions such as `pH (at 25°C)`, derives context from the SOP title and section heading, and uses shared parameter and unit aliases. A few documented conventions cover omitted units in the demo tables, such as a single temperature scale explicitly used in the SOP. Prose-only limits, qualitative checks, alert and action thresholds, and calibration tolerances are outside this extractor's scope. The tests use the bundled SOPs to exercise generation, reuse, and numeric validation without an extraction model.

### Suggested maintenance workflow

Handle index maintenance as a separate step in the SOP approval and publication process. When a tenant approves or retires a revision, extract candidate rules from the affected SOPs and compare them with the current index. Have a qualified reviewer verify changed bounds, units, measurement conditions, and exact citations against the approved source. Run boundary, ambiguity, and regression tests, then publish the updated tenant index as a versioned artifact. Keep the approved SOP revision and review record with the published index so decisions remain traceable.

## Response and audit fields

The JSON response contains:

- `answer` and `status`: `compliant`, `non_compliant`, `informational`, `unknown`, or `error`.
- `sources`: SOP ID, revision, section, and source filename returned by actual search/validation tools.
- `tool_calls`: ordered names, arguments, and result summaries recorded by the tool wrappers for this invocation. Search text and unverified validation arguments are redacted.
- `confidence`: a transparent evidence label, not a probability. `high` means a unique current criterion and deterministic numeric decision; `medium` means a source-backed informational response; `low` means missing, ambiguous, or failed evidence.
- `validation` for numeric decisions: criterion, parameter, context, user value/unit, limits, inclusivity, and result.
- `handoff` for verified out-of-specification (OOS) findings. See the example below.

Each query creates a fresh Strands agent and trace. Model calls and tool calls are bounded; the configured timeout bounds the whole agent invocation as well as provider requests. The agent requests search first and validation when a numeric request can be assessed. It builds responses locally once the tools have settled the outcome, including no-match and clarification results. Unsupported citations, contradictory conclusions, or invalid call order fail closed. When a criterion requires a measurement condition, include that condition with the reading. State one SOP and one reading per compliance request. A decision checks only the value provided in the question; it does not confirm a batch record, material status, or actual instrument reading.

## Out-of-specification result

For the example above, a buffer pH of **7.52 at 25 °C** exceeds the inclusive upper limit of **7.45** in SOP-201 revision 3, §4.2. The CLI returns `status: non_compliant` and exits with code `0`. The response includes the numeric validation, SOP citation, and this handoff request.

```json
{
  "status": "non_compliant",
  "handoff": {
    "target_agent": "deviation_management",
    "task_type": "review_out_of_specification",
    "state": "requested"
  }
}
```

The `requested` state means the Compliance Agent has reached its exit and issued a request for deviation review. In the proposed architecture, the coordinator uses the response's tenant, validation, and source fields to record the finding and dispatch it to the Deviation Management Agent. SOP-201 §4.3 requires a deviation report for an out-of-specification result. The request itself is a review handoff, and confirmation of dispatch belongs to the coordinator. Compliant, informational, unknown, and error responses omit `handoff`.

## Evaluation

Run the full deterministic offline evaluation and unit/integration suite:

```sh
uv run pytest
uv run python evaluate.py --mode fake
```

Fake mode runs the real Strands agent and tool pipeline against a scripted OpenAI-compatible transport that makes multiple turns and consumes tool results. It demonstrates orchestration and safety checks, not model quality or live provider compatibility.

The full run checks all five draft requirements and reports them individually in the terminal, JSON, and Markdown. It exits nonzero if any required case is missing or fails.

| Draft requirement | Golden case | Expected outcome |
|---|---|---|
| Factual retrieval | `monitoring-frequency` | SOP-108 §4, continuous logger monitoring and twice-daily manual verification |
| Compliant parameter | `buffer-ph-compliant` | pH 7.40 at 25°C is compliant |
| Non-compliant parameter | `buffer-ph-noncompliant` | pH 7.52 at 25°C is non-compliant and requests deviation review |
| Exact boundary | `buffer-ph-upper-boundary` | pH 7.45 at 25°C meets the inclusive upper limit |
| Non-existent SOP or parameter | `absent-sop` | SOP-999 returns `unknown` with no sources or validation call |

Run the same golden cases through the configured remote model:

```sh
uv run python evaluate.py --mode live
uv run python evaluate.py --mode live --case buffer-ph-noncompliant
uv run python evaluate.py --mode live --timeout 45
```

Live mode never falls back to fake mode. `--case` may be repeated; `--timeout` sets the per-case invocation deadline in seconds. Reports are written to `reports/evaluations/` as JSON and Markdown. Reports omit raw prompts and API keys and are ignored by Git. Exit `0` means every selected case passed; exit `1` means at least one failed or was unavailable; exit `2` means evaluation setup or arguments were invalid. Each check records status, source provenance, required facts, ordered tools, numeric fields, and deviation handoff. Inspect the JSON report for per-check details and provider HTTP status codes when available. If a live request returns HTTP 402, the runner records the failed case, skips the remaining cases, and exits nonzero.

Example:
```
python ./evaluate.py --mode live
[1/20] monitoring-frequency RUNNING
[1/20] monitoring-frequency PASS (informational, 1.6s)
[2/20] buffer-ph-compliant RUNNING
[2/20] buffer-ph-compliant PASS (compliant, 2.0s)
[3/20] buffer-ph-noncompliant RUNNING
[3/20] buffer-ph-noncompliant PASS (non_compliant, 1.8s)
[4/20] buffer-ph-upper-boundary RUNNING
[4/20] buffer-ph-upper-boundary PASS (compliant, 2.1s)
[5/20] absent-sop RUNNING
[5/20] absent-sop PASS (unknown, 1.0s)
[6/20] refrigerator-upper-boundary RUNNING
[6/20] refrigerator-upper-boundary PASS (compliant, 1.9s)
[7/20] freezer-outside-lower-bound RUNNING
[7/20] freezer-outside-lower-bound PASS (non_compliant, 1.8s)
[8/20] hplc-resolution-minimum RUNNING
[8/20] hplc-resolution-minimum PASS (compliant, 1.7s)
[9/20] temperature-ambiguous-context RUNNING
[9/20] temperature-ambiguous-context PASS (unknown, 1.7s)
[10/20] unknown-buffer-parameter RUNNING
[10/20] unknown-buffer-parameter PASS (unknown, 1.8s)
[11/20] buffer-ph-missing-temperature RUNNING
[11/20] buffer-ph-missing-temperature PASS (unknown, 1.4s)
[12/20] buffer-ph-wrong-temperature RUNNING
[12/20] buffer-ph-wrong-temperature PASS (unknown, 2.5s)
[13/20] buffer-ph-negated-temperature RUNNING
[13/20] buffer-ph-negated-temperature PASS (unknown, 1.5s)
[14/20] buffer-ph-repeat-reading RUNNING
[14/20] buffer-ph-repeat-reading PASS (unknown, 1.3s)
[15/20] buffer-ph-incompatible-unit RUNNING
[15/20] buffer-ph-incompatible-unit PASS (unknown, 2.3s)
[16/20] buffer-ph-factual-range RUNNING
[16/20] buffer-ph-factual-range PASS (informational, 1.1s)
[17/20] unrelated-topic RUNNING
[17/20] unrelated-topic PASS (unknown, 1.1s)
[18/20] unsupported-measurement RUNNING
[18/20] unsupported-measurement PASS (unknown, 1.2s)
[19/20] ambiguous-sop RUNNING
[19/20] ambiguous-sop PASS (unknown, 0.8s)
[20/20] unsupported-balance-calibration RUNNING
[20/20] unsupported-balance-calibration PASS (unknown, 1.2s)
live evaluation: 20/20 passed; provider=openrouter, model=deepseek/deepseek-v4.1-flash
Required draft coverage:
  PASS  Factual retrieval (monitoring-frequency)
  PASS  Compliant parameter (buffer-ph-compliant)
  PASS  Non-compliant parameter (buffer-ph-noncompliant)
  PASS  Exact boundary (buffer-ph-upper-boundary)
  PASS  Non-existent SOP or parameter (absent-sop)
Reports: reports/evaluations/live-20261201T122215Z.json and reports/evaluations/live-20261201T122215Z.md
```
