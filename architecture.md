# Lab Compliance Platform — Multi-Agent Architecture

**Scope:** Evolve the existing Lab Compliance Agent into a platform supporting three collaborating agents, four engineering teams and twelve enterprise tenants. Sample Tracking remains a future extension.

**Assumption:** AWS Bedrock AgentCore is the existing execution platform. Strands Agents SDK is proposed as the common agent development framework. Existing laboratory systems and knowledge bases remain authoritative; their internal architecture is outside this design.

## 1. System diagram

![System architecture](diagrams/system-architecture.png)

| Agent | Responsibilities | Required tools and evidence |
|---|---|---|
| Lab Compliance (existing) | Answer SOP questions and validate experimental parameters; identify compliance violations. | SOP retrieval, applicable tenant rules, deterministic parameter validation. |
| Instrument Monitoring | Monitor HPLC, pH meters and balances; flag calibration due/overdue; correlate instrument status with affected SOPs. | Instrument readings, calibration history and schedules, SOP retrieval. |
| Deviation Management | Draft deviation reports, suggest corrective actions and track resolution progress. | Compliance findings, instrument evidence, approved procedures and existing deviation records. |

Refactor the existing agent by extracting common retrieval, audit, tenant-context and tool interfaces while preserving its compliance behaviour. Implement the two new agents against those interfaces. AgentCore Runtime hosts independently versioned agents; Strands provides model and tool interaction. AgentCore Gateway governs external tool access. Deterministic calculations and record lookups remain tools rather than separate agents. The same agent contract can support the planned Sample Tracking Agent.

## 2. Agent communication pattern

**Chosen pattern: deterministic orchestration with typed agent tasks.** A coordinator routes immediate requests to the appropriate agent. Step Functions Standard is proposed for durable asynchronous collaboration. Agents request other agents' capabilities through the coordinator rather than invoking their runtimes directly.

Each invocation carries a task type, task ID, correlation ID, trusted tenant/user context and typed payload. Results contain a status, domain output and evidence references. Agents do not share mutable conversation memory. The orchestrator owns task progress and routing; agents own domain decisions and requests for additional evidence.

| Alternative | Decision and reasoning |
|---|---|
| Direct agent calls | Rejected: couples agents and duplicates authorization, timeout and recovery logic. |
| Autonomous supervisor / blackboard | Rejected: adds nondeterministic routing or shared-state complexity to a known collaboration pattern. |
| General event bus | Deferred: explicit orchestration is simpler for three agents and makes task dependencies visible. |
| Deterministic orchestration | Chosen: predictable handoffs, independent agent ownership and centralized recovery. |

### Example: compliance violation

A pH reading of 7.52 at 25°C is checked against SOP-201 revision 3, section 4.2 (acceptable range 7.35–7.45). Section 4.3 requires a deviation report per SOP-010.

![Compliance and deviation collaboration](diagrams/deviation-workflow.png)

The Compliance Agent returns an OOS finding and requests deviation handling. The coordinator durably records the finding and follow-up obligation before acknowledging the result. The Deviation Management Agent receives the finding and, when calibration evidence is needed, requests an Instrument Monitoring task through the orchestrator. That task checks calibration at the time of the reading, not merely current status. The orchestrator supplies the evidence to a subsequent Deviation Management task, which drafts the report, suggests corrective actions and tracks resolution using the existing deviation records.

**Explicit Compliance Agent exit.** After a source-backed, deterministic `non_compliant` result, the agent returns the finding and a typed handoff request in the same response.

```json
{
  "handoff": {
    "target_agent": "deviation_management",
    "task_type": "review_out_of_specification",
    "state": "requested"
  }
}
```

The coordinator takes the trusted tenant and correlation context from the invocation, and the criterion, measured value, limits and SOP provenance from the validated finding. It records the finding and creates an idempotent follow-up task. The Deviation Management Agent reviews the applicable procedure and determines the appropriate action. For the SOP-201 example, that review leads to a deviation report under section 4.3. Compliant, informational, unknown and error outcomes leave this handoff absent. Unknown findings can follow the existing authorized-review escalation path.

**Part 3 boundary.** The local prototype implements tenant-scoped retrieval, a deterministic numeric decision, a per-invocation tool trace and this return contract. The production proposal adds the authorized coordinator, durable task and audit records, approved/effective SOP revision selection, and the downstream agent runtime. The local `requested` state records the agent's routing decision. The coordinator owns dispatch and confirmation.

The initial compliance response does not wait for downstream work. Follow-up initiation is retried and reconciled if interrupted. SOP-010 is not supplied in the assessment; its specific procedures must not be invented.

## 3. Shared services design

| Capability | Shared responsibility | Agent-owned responsibility |
|---|---|---|
| Retrieval / knowledge base | Common authorized retrieval interface; tenant and document scope; applicable approved revision; source references. | Domain query strategy and evidence interpretation. Compliance retrieves SOPs; Instrument Monitoring retrieves calibration evidence; Deviation Management retrieves procedures and case evidence. |
| Audit logging | Capture every agent action through trusted runtime/tool wrappers; protected durable records and authorized audit access. | Supply domain findings, evidence and decision references. Agents cannot edit audit records. |
| Tenant isolation | Verify identity and permissions; propagate trusted tenant context to all agent and tool calls. | Use the provided context; never derive authorization from model output. |
| Tool registry | Register approved tools with versioned schemas, owner, allowed agent roles and lifecycle status; expose only authorized tools. AgentCore Gateway governs external invocation. | Implement and test domain tools; maintain their contracts. Local deterministic tools follow the same authorization and audit conventions. |

**Retrieval:** Reuse the existing knowledge base and expose it through the shared interface. Select the applicable approved SOP revision and tenant-specific rules for the task; retain evidence references. Historical checks use the revision effective at the relevant time. Deterministic validators apply verified rules rather than invented model-generated thresholds. Different domain data sources need not share one physical index.

**Audit:** Capture model invocations, retrieval, tool calls, agent handoffs, decisions, failures and escalations, including tenant, actor/service identity, timestamp, task/correlation ID, action, outcome, relevant versions and evidence references. Protect records against unauthorized modification or deletion and retain them according to applicable policy. Where regulated records change, capture previous/new values and reasons as applicable. Critical actions require durable audit acceptance and recoverable outcome recording. Operational traces alone are not the regulatory audit trail. This design supports the stated 21 CFR Part 11 audit requirement; full compliance also depends on existing platform controls and validation.

**Team ownership:** Propose shared ownership of the common framework and contracts, with domain teams owning individual agents, tools and evaluations. A common SDK, typed interfaces and reusable test fixtures reduce duplicated work across the four teams and support engineers of different experience levels. Each agent can be released independently subject to contract and regression tests.

## 4. Tenant isolation strategy

Use shared agent compute with enforced tenant-scoped access. Runtime session isolation complements, but does not replace, data authorization.

| Layer | Isolation control |
|---|---|
| Data layer | Authorize tenant ownership and user permissions independently for SOPs, readings, calibration records, deviation records and audit logs. Scope storage access and caches to tenant and permissions. |
| Agent runtime | Bind sessions and task/workflow identifiers to verified tenant context. Use least-privilege agent identities and tool allowlists. Preserve initiating-user attribution in asynchronous tasks. |
| Retrieval scope | Enforce tenant and document authorization before ranking or returning evidence. Use tenant partitions or mandatory server-side filters and applicable approved revisions. |

Trusted application code supplies tenant context; the model cannot override it. A Tenant A agent requesting a Tenant B resource is denied even if it knows the identifier. Missing or invalid context fails closed. Cross-tenant negative tests cover retrieval, tools, sessions, caches, audit access and workflow replay.

## 5. Failure and escalation model

Agent tasks are bounded and restartable. The orchestrator preserves completed task results and retries from the last durable task boundary rather than reconstructing interrupted model reasoning. State-changing operations use idempotency keys; uncertain outcomes are reconciled before retry. All failures and escalations are audited.

| Failure | Recovery and escalation |
|---|---|
| Agent fails mid-task | Retry transient failures within a bounded budget. Restart the failed task; preserve completed results. Escalate persistent technical failures to platform operations and incomplete domain work to an authorized human. |
| Inter-agent communication breaks | Apply timeouts, validate responses and retry through the orchestrator. Preserve task progress and report unavailable dependencies. |
| SOP or compliance evidence missing | Return `unable_to_determine`, never a presumed pass. Escalate for authorized review. |
| Deviation initiation fails | Preserve the OOS finding and pending follow-up obligation. Retry idempotently and escalate if unresolved; do not report the deviation as started until confirmed. |
| Instrument evidence unavailable | Mark calibration status unknown; retry or draft with an explicit evidence gap. Do not infer calibration status. |
| Deviation task fails | Preserve the compliance finding and completed evidence; retry drafting or escalate for manual handling. |
| Compliance-critical action or audit unavailable | Do not acknowledge successful completion. Block new regulated mutations when durable audit acceptance is unavailable; reconcile uncertain outcomes and escalate to authorized personnel. |

Retry budgets and escalation deadlines follow tenant policy. Human escalation uses the existing platform mechanisms; approval roles and laboratory resolution procedures are not redesigned here.

## 6. Trade-off table

| Decision | Option A | Option B | Chose | Reasoning |
|---|---|---|---|---|
| Agent boundaries | One agent with all tools | Specialized agents | B | Independent domain ownership and constrained capabilities. |
| Communication | Direct agent delegation | Deterministic orchestration | B | Explicit dependencies and consistent recovery. |
| Task state | Agent session memory | Durable orchestration state | B | Follow-up tasks survive agent restarts. |
| Knowledge retrieval	| Agent-specific retrieval implementations | Shared tenant-aware retrieval service | B | Reuses existing retrieval capabilities and ensures consistent access control, SOP revision handling and audit logging across agents. |
| Tenant isolation | Dedicated stack per tenant | Shared compute, enforced tenant scope | B initially | Proportionate to twelve tenants, subject to tenant requirements. |
| Audit | Operational traces alone | Protected shared audit records | B | Trusted attribution, integrity and retention for regulatory evidence. |
