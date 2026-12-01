# Code Review — SOP Retrieval Service

## 1. Summary

The module implements a basic RAG retrieval mechanism using OpenAI embeddings, in-memory document storage, cosine similarity, and a JSON-based query-result cache.

The implementation is understandable as a single-tenant prototype, but it is not suitable for a multi-tenant laboratory environment without addressing security, cache correctness, document lifecycle, and auditability.

**Recommendation:** Request changes before production integration.

## 2. Findings

| ID | Severity | Area | Finding |
|---|---|---|---|
| CR-01 | Critical | Security | Missing tenant isolation |
| CR-02 | High | Cache | Cache key ignores `top_k` and retrieval scope |
| CR-03 | High | Cache | Stale SOP results and uncontrolled persistence |
| CR-04 | High | Reliability | Unsafe concurrent cache access |
| CR-05 | High | Reliability | Network calls during module import |
| CR-06 | High | Auditability | Missing retrieval audit trail |
| CR-07 | High | Data governance | Full SOP content sent to external embedding provider |
| CR-08 | Medium | Retrieval | Whole-document embeddings |
| CR-09 | Medium | Reliability | Non-idempotent document loading |
| CR-10 | Medium | Reliability | Missing error handling and input validation |
| CR-11 | Medium | Retrieval | No relevance threshold or document provenance |
| CR-12 | Medium | Scalability | Linear search and unbounded cache |
| CR-13 | Low | Maintainability | Global state, hardcoded configuration and unused imports |

## 3. Detailed review

### CR-01 — Missing tenant isolation (Critical)

**Location:** `load_documents()`, `search()`, `search_with_cache()`

All documents are loaded into a shared global list. Neither retrieval nor caching receives an authenticated tenant context. If multiple tenants use this service, one tenant could receive another tenant's SOPs.

**Recommendation:** Derive tenant identity from trusted authentication context, enforce authorization at the retrieval boundary, and scope document storage, vector search and caches by tenant and applicable access permissions. Do not rely on an agent or an LLM to enforce isolation.

### CR-02 — Incorrect cache key (High)

**Location:** `search_with_cache()`

The cache is keyed only by query text. Calling `search_with_cache("calibration", top_k=1)` followed by the same query with `top_k=3` returns the previously cached single result.

**Recommendation:** Include all result-affecting parameters in the cache key: tenant, authorization scope, query, `top_k`, retrieval configuration and knowledge-base revision. Alternatively, cache query embeddings rather than complete search results; authorization and retrieval must still be enforced on every request.

### CR-03 — Stale SOP results and uncontrolled persistence (High)

**Location:** `query_cache.json`, `documents`

Cached results contain complete SOP content and have no expiry or invalidation mechanism. Updated, withdrawn or deleted SOPs may continue to be returned. The in-memory document collection also has no refresh mechanism.

**Recommendation:** Track approved SOP versions and effective status. Invalidate affected cached results when documents or permissions change. Apply appropriate access controls, retention and encryption to persisted content. A TTL alone does not guarantee that withdrawn SOPs stop being returned immediately.

### CR-04 — Unsafe concurrent cache access (High)

**Location:** `search_with_cache()`

Concurrent requests can read the same cache state and overwrite each other's updates. A reader may also encounter a partially written JSON file, causing decoding errors.

**Recommendation:** Use a concurrency-safe cache with atomic operations. If retaining a local file for a prototype, use appropriate locking across readers and writers and atomic file replacement.

### CR-05 — Network calls during module import (High)

**Location:** `client = ...`, final `load_documents()` call

Importing the module requires an API key, filesystem access and successful embedding requests for every SOP. A missing key, unavailable provider or invalid document can prevent the application from starting. Each process may repeat the embedding work.

**Recommendation:** Separate document ingestion from online retrieval. Persist embeddings and initialize dependencies explicitly. Handle startup readiness and provider failures without silently serving incomplete data.

### CR-06 — Missing retrieval audit trail (High)

**Location:** Entire module

The only operational record is a printed document count. There is no record of who requested retrieval, which SOP versions were returned, or whether the operation succeeded.

**Recommendation:** Integrate with the shared audit service. Record tenant, actor or agent identity, correlation ID, timestamp, operation, retrieval configuration, returned document IDs and versions, and outcome. Record cache hits and failures as well. Protect audit records against unauthorized access and modification; avoid logging raw sensitive content by default.

### CR-07 — External processing of SOP content (High)

**Location:** `get_embedding()`

Full SOP text and user queries are transmitted to an external embedding provider. The module does not demonstrate whether this processing is authorized under tenant-specific data handling requirements.

**Recommendation:** Use an approved embedding provider and verify applicable contractual, retention, residency and confidentiality requirements. Centralize provider access and configuration. This is a governance risk, not evidence that the provider actually mishandles data.

### CR-08 — Whole-document embeddings (Medium)

**Location:** `get_embedding(content)`

Each SOP is represented by one vector. Relevant individual procedures may be obscured by unrelated content, and long SOPs may exceed the embedding model's input limit.

**Recommendation:** Split SOPs into meaningful sections or chunks, preserve section and version metadata, and retrieve relevant passages rather than entire documents. Evaluate retrieval quality against representative laboratory queries.

### CR-09 — Non-idempotent document loading (Medium)

**Location:** `load_documents()`

Repeated calls append documents to the existing global list, producing duplicate records. A failure midway through ingestion can leave a partially populated collection that `search()` subsequently treats as initialized.

**Recommendation:** Build and validate a replacement index before publishing it, or use persistent ingestion with stable document identifiers and idempotent upserts.

### CR-10 — Missing error handling and input validation (Medium)

**Location:** `load_documents()`, `get_embedding()`, `cosine_similarity()`, `search()`

The module does not explicitly handle missing directories, unreadable files, malformed cache files, exhausted API retries or invalid queries. Negative `top_k` values produce unintended slicing behavior. `zip(a, b)` silently truncates mismatched vectors.

**Recommendation:** Validate non-empty queries, bounded positive `top_k`, and compatible embedding dimensions. Specify UTF-8 for Markdown files. Handle expected failures explicitly, use bounded retry and timeout policies, and distinguish retrieval failure from a valid empty result. The SDK may provide default retries, but application-level failure handling remains necessary.

### CR-11 — No relevance threshold or document provenance (Medium)

**Location:** `search()`

The service returns the highest-ranked documents even when none are sufficiently relevant. Results contain filenames and scores but no stable document ID, SOP version, section reference or approval status.

**Recommendation:** Return traceable source references and support an explicit no-relevant-evidence outcome. Calibrate relevance thresholds against evaluation data rather than choosing an arbitrary score. Downstream agents should not treat similarity scores as proof of procedural compliance.

### CR-12 — Scalability limitations (Medium)

**Location:** `search()`, `search_with_cache()`

Every uncached query scans all document vectors and sorts all results. The complete JSON cache is read and rewritten for each cache miss, and grows without a size limit.

**Recommendation:** For larger collections, use a persistent vector index with tenant-scoped filtering and bounded caching. For a small prototype, linear search is acceptable; introduce additional infrastructure only when workload or isolation requirements justify it.

### CR-13 — Maintainability (Low)

**Location:** Module-wide

Global mutable state, hardcoded paths, a hardcoded model name, direct provider calls and an unused `List` import make testing and configuration harder.

**Recommendation:** Introduce explicit configuration, dependency injection, typed retrieval inputs and outputs, and separate ingestion, embedding, retrieval and caching responsibilities. Remove unused imports and replace `print()` with structured operational logging.

## 4. Recommended service boundary

The retrieval capability should be shared across agents rather than independently implemented by each agent.

```text
Agent
  |
  v
Shared retrieval service
  |-- Tenant context and authorization
  |-- Approved embedding provider
  |-- Tenant-scoped SOP index
  |-- Optional scoped cache
  `-- Shared audit service
```

The agent owns the decision to request evidence and how to use it. The retrieval service owns authorization, document selection, version handling and retrieval traceability. If exposed through a tool registry, the registered tool should invoke this same service boundary rather than bypassing it.

## 5. Required tests

| Test | Expected outcome |
|---|---|
| Identical query from two tenants | No cross-tenant documents or cached results |
| Access permission revoked | Previously accessible SOP is no longer returned |
| Same query with different `top_k` | Correct result limit on both calls |
| SOP updated or withdrawn | Obsolete content is not returned as current evidence |
| Concurrent cache writes | No corruption or lost updates |
| Embedding provider unavailable | Explicit failure; no misleading successful result |
| Ingestion interrupted | No partially published index |
| Repeated ingestion | No duplicate documents |
| Long SOP | Successful chunked ingestion or explicit validation failure |
| Empty query, negative `top_k`, mismatched vectors | Invalid inputs rejected |
| Irrelevant query | Explicit no-relevant-evidence outcome |
| Successful, failed and cached retrieval | Tenant-scoped, correlated audit records |

## 6. Conclusion

Prioritize tenant isolation, cache correctness, SOP version handling and retrieval auditability before integrating this module into the multi-agent architecture. Separate ingestion from retrieval and introduce explicit failure handling next. Retrieval quality and scalability improvements can then be validated against actual SOP collections and expected workloads.

The review assumes a production multi-tenant laboratory context. Severity would be lower for some findings in a disposable, single-user prototype. No specific database, cache technology or cloud provider is mandated by this review.
