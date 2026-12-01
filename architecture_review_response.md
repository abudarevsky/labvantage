# Architecture Review Response

Hi Priya,

Thanks for the review. I agree that we should keep the architecture proportionate to three agents and twelve tenants. The objective is to evolve the existing platform, not to introduce distributed infrastructure simply because we are adding agents. Your feedback helps clarify where separation adds value and where shared capabilities are sufficient.

## 1. Agent communication

I agree with API-layer orchestration as the starting point. The collaboration patterns are sufficiently well defined that we do not need a general-purpose agent-to-agent messaging layer or an autonomous supervisor.

The proposed Part 1 design uses a deterministic coordinator at the application layer. It routes typed tasks to agents, propagates trusted tenant context and correlates their results. Agents can request additional capabilities through the coordinator without knowing each other's runtime endpoints.

I would distinguish immediate request orchestration from asynchronous follow-up. An SOP question or parameter validation can be handled directly by the coordinator. A deviation workflow, however, must survive the end of the original API request and recover from interruptions. For that purpose, I propose Step Functions Standard, rather than building our own durable workflow engine.

This introduces some workflow configuration, but avoids a general message bus, distributed event contracts and agent-specific retry implementations. I would revisit a message bus if we develop genuine fan-out requirements or independent event consumers that are difficult to accommodate through explicit orchestration.

## 2. Shared knowledge base

I agree with your concern about forcing different query patterns into a single index. I would separate the retrieval interface from its underlying data sources and indexing strategy.

The shared retrieval capability should enforce tenant authorization, applicable SOP revisions, evidence references and audit logging. It does not need to prescribe one embedding model, chunking strategy or ranking algorithm for every domain.

For example, the Compliance Agent needs semantic retrieval over approved SOPs, while the Instrument Monitoring Agent may primarily need structured lookups of calibration dates, instrument identifiers and readings. The latter does not necessarily require a vector index at all. Both agents may also need access to the same approved SOP corpus.

I would reuse the existing SOP retrieval implementation initially and allow domain-specific retrieval implementations or registered tools behind consistent access contracts. I would introduce separate indexes where retrieval evaluations or measured performance demonstrate a benefit, rather than duplicating the SOP corpus for every agent upfront.

Your feedback also highlights an ambiguity in my original trade-off table. The decision should be between agent-specific retrieval implementations and a shared tenant-aware retrieval capability, not between a physical index and a shared interface. The physical indexing strategy can evolve independently. A shared interface alone does not eliminate bottlenecks; latency, throughput and retrieval quality should be measured as usage grows.

## 3. Failure handling

I agree that an unavailable Deviation Management Agent must not prevent a completed compliance determination from reaching the user.

For example, if the Compliance Agent determines that a pH reading of 7.52 is outside the applicable SOP-201 range of 7.35–7.45, the coordinator should durably record the OOS finding, its audit evidence and the obligation to initiate deviation handling. Once that succeeds, it returns the compliance result without waiting for the downstream agents.

The response distinguishes the compliance finding from the follow-up status. The user can receive an OOS result with deviation handling pending, or a warning that automated deviation handling could not be completed if that failure is already known. We must not report a deviation as created until its creation is confirmed.

The asynchronous workflow retries transient failures within a bounded budget, preserves completed task results and escalates persistent failures through existing platform mechanisms. Follow-up initiation is recoverable, and state-changing operations are idempotent so retries do not create duplicate deviation records. If calibration evidence is unavailable, the workflow records that evidence gap rather than assuming the instrument was compliant.

There is one important distinction: if the initial finding and required audit evidence cannot be durably recorded, the system must not acknowledge successful completion of the compliance operation. A downstream drafting failure and an inability to record the original compliance finding are different failure classes.

## 4. Do we need three separate agents?

A single agent with three tool sets is a credible alternative. It would reduce deployment and integration overhead and could be sufficient if the new capabilities were primarily straightforward record lookups or deterministic checks. I would not create a separate agent for every tool or business operation.

I still favour three specialized agents for the proposed scope because their responsibilities and execution patterns differ:

- **Lab Compliance:** interactive SOP questions and parameter validation, with strong evidence and deterministic rule-checking requirements.
- **Instrument Monitoring:** monitoring and interpretation of instrument status, calibration history and affected SOPs.
- **Deviation Management:** evidence gathering, report drafting, corrective-action suggestions and tracking resolution progress.

With four engineering teams, these boundaries also provide a basis for independent ownership, domain-specific evaluations, restricted tool access and separate release cycles. A single agent would require careful routing between tool sets and could increase the regression surface as each domain evolves. However, separate agents introduce contract testing, orchestration and cross-agent debugging costs; those costs are real.

I would therefore preserve the existing Compliance Agent, extract common capabilities incrementally and implement the new agents against shared contracts. Deterministic calculations and simple data lookups remain tools. Separate agents do not require separate infrastructure stacks or a different framework for each team.

I would validate the separation through domain and end-to-end evaluations. If a proposed agent turns out to add no meaningful reasoning, independent lifecycle or ownership boundary, I would implement that capability as a tool instead. The planned Sample Tracking Agent can use the same criteria rather than being added automatically.

## Conclusion

Your review reinforces the case for simple application-level coordination, flexible retrieval implementations and explicit partial-failure semantics. I retain the three-agent design as a proportionate starting point for the planned responsibilities and team structure, while keeping the boundaries open to revision based on implementation experience.

The proposed Part 1 architecture reflects these principles. The retrieval trade-off wording should also be updated to distinguish the shared interface decision from physical indexing. The underlying laboratory systems, human approval processes and storage implementations remain outside the scope of this refactoring.

Thanks — I look forward to discussing these trade-offs together.
