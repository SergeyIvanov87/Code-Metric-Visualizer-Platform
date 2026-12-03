# Agentic RAG implementation, version 2: architecture review

## Review scope

This review evaluates [`implementation_v2.md`](implementation_v2.md) against
the current `ai_agent`, `ai_chat_agent`, tool-factory, filesystem API, REST, and
HTTP-proxy implementation. It also compares version 2 with the architecture in
[`implementation_v1.md`](implementation_v1.md) and the findings in
[`Review_v1.md`](Review_v1.md).

The review concentrates on the new retrieval/inference boundary. Version 1's
storage consistency, recovery, security, and retrieval-quality findings remain
relevant where version 2 leaves those mechanisms unchanged.

## Executive assessment

Version 2 is a substantial architectural improvement over version 1. It turns
the original RAG agent into two cohesive services:

- `ai_agent` is a reusable retrieval and document-indexing service; and
- `ai_chat_agent` is a model runtime and tool-orchestration service.

The boundary is placed in the right location. Retrieval returns fully resolved
documents rather than leaking Chroma access or requiring the chat service to
call `docs_dispatcher`. The chat side depends on a versioned schema and a
generic tool adapter, not on the retrieval implementation. This is meaningful
decoupling at source and image level.

The implementation is not yet fully decoupled at deployment and contract-
governance level. The default chat composition still includes the whole RAG
stack, the chat dependency manifest declares more APIs than the active code
uses, and the producer/consumer schema is copied rather than compatibility-
checked. Functional tests prove both sides independently but do not yet prove a
real chat-to-RAG exchange.

The shared filesystem transport is **not** assessed as a location-independence
weakness. It is the canonical local protocol, while `fs_api_proxy/http_proxy`
and a `rest_api` sidecar provide the repository's remote projection. The
remaining review concern is whether that distributed composition is packaged
and tested with the same contract, timeout, and error semantics—not whether the
business services speak HTTP directly.

| Area | Assessment |
| --- | --- |
| Business-responsibility separation | Strong |
| Source-level dependency direction | Strong |
| Runtime image separation | Good |
| API contract | Good first version, incomplete governance |
| Failure containment | Improved, with process-lifecycle costs |
| Deployment independence | Partially implemented |
| Local/remote transport strategy | Sound sidecar-based design |
| Functional verification | Good component coverage, missing real boundary test |
| Version 1 storage risks | Inherited and largely unchanged |

## Comparison with version 1

| Concern | Version 1 | Version 2 | Assessment |
| --- | --- | --- | --- |
| Primary service boundary | One logical RAG agent owns retrieval and answer generation | `ai_agent` owns retrieval; `ai_chat_agent` owns inference | Clear improvement in cohesion |
| Chat dependency on Chroma | Direct within the agent execution path | None in the active chat path | Stronger information hiding |
| Chat dependency on embeddings | Query embedding happens inside the agent | Query embedding remains entirely in `ai_agent` | Correct placement; embedding/index configuration stays consistent |
| Document resolution | Agent calls `docs_dispatcher` after Chroma search | `ai_agent` resolves content before returning `rag_search` | Prevents a leaky two-service retrieval protocol |
| Reuse | Retrieval is tied to the answering agent | Any schema-compatible consumer can call `rag_search` | Better platform capability |
| Model and retrieval packaging | LLM and RAG dependencies are conceptually combined | Separate images and dependency sets | Smaller failure and hardware domains |
| Scaling | Retrieval and inference scale together | They can scale according to vector/embedding versus LLM load | Better architectural option, though current Compose remains coupled |
| Grounding policy | Tool output is passed to the LLM | Retrieval is forced; repeated failure refuses ungrounded output | Stronger explicit safety behavior |
| Source IDs | Primarily model-level context/citation behavior | Application extracts IDs from successful tool artifacts | Better machine-verifiable provenance envelope |
| Local communication | Internal implementation calls | Versioned filesystem API with session results | Stronger contract boundary |
| Remote communication | Not a defined service boundary | Local filesystem dependency can be projected through `http_proxy` to `rest_api` | Sound transport adaptation without business-code coupling |
| Storage ownership | Filesystem authority, SQL metadata/IDs, Chroma derived index | Unchanged | v1 strengths and risks carry forward |

Version 2 is an additive decomposition rather than a replacement for version
1's persistence model. It changes who may perform retrieval and who may consume
retrieved content, but it does not change the durable commit order, index
reconciliation, chunk representation, or document authority.

## Strengths

### The split follows cohesive bounded contexts

The responsibilities on both sides change for related reasons:

- document and vector operations change with storage and retrieval policy;
- model loading, prompts, tool policy, and answer generation change with the
  inference runtime; and
- the `rag_search` schema changes only when the boundary between those contexts
  changes.

This is preferable to splitting at the Chroma result boundary. If
`ai_chat_agent` received only vector IDs, it would still need dispatcher access
and would own part of retrieval. Returning resolved documents keeps semantic
search and content hydration inside one service.

### Dependency inversion is implemented, not merely documented

`agentic_rag.py` imports `create_filesystem_api_tool` and a JSON dependency
schema. It does not import `chromadb`, the embedding model, `rag_search.py`, or
dispatcher wrappers. The generic factory knows how to turn typed API schemas
into LangChain tools but has no RAG-specific branches.

This gives three replaceable layers:

1. LangChain depends on a generated tool;
2. the generated tool depends on a filesystem API contract; and
3. deployment chooses whether that contract is served locally or projected to
   HTTP.

The direction is correct: chat policy depends on an abstraction owned by the
provider contract, while `ai_agent` remains unaware of LangChain.

### The provider returns a complete retrieval result

`ai_agent` performs query embedding once, searches selected collections,
applies distance bounds, globally orders results, caps the result count, and
reads accepted IDs through `docs_dispatcher`. The response contains collection,
ID, distance, and content.

This preserves two important version 1 decisions:

- Chroma remains a derived index and does not become the content store; and
- stored content is still obtained through the dispatcher boundary.

It also prevents inconsistent query embeddings or thresholds between chat and
retrieval replicas.

### Grounding failure is explicit

The middleware forces retrieval before a final answer. It distinguishes a
successful empty result from a failed tool call, retries one retrieval error,
and then raises instead of allowing an answer from model memory. The response's
`source_ids` are derived from successful tool artifacts rather than parsed from
untrusted model prose.

This is more robust than relying only on a system prompt. The model still owns
the natural-language answer, but application code owns whether retrieval
succeeded and which IDs were actually returned.

### Runtime dependencies and hardware concerns are better isolated

The retrieval image contains Chroma and embedding dependencies without the LLM
runtime. The chat image contains `llama-cpp-python`, LangChain, and inference
profiles without Chroma or FastEmbed. This separation reduces accidental
coupling and allows inference-specific CPU, NVIDIA, or Vulkan builds without
placing those concerns into the RAG service.

It also creates a natural operational split: vector search and embedding load
can be observed independently from model token generation.

### Local and remote transports preserve the same business contract

The local filesystem protocol is appropriate for co-located services: it
provides discovery, generated nodes, session correlation, and established
readiness behavior without requiring every service to implement an HTTP
server.

For remote placement, the repository already provides the complementary
sidecars:

- `rest_api` sits with `ai_agent` and exposes its live filesystem API over
  HTTP; and
- `fs_api_proxy/http_proxy` sits with `ai_chat_agent`, observes its missing
  dependency schemas, materializes local proxy nodes, and forwards calls over
  HTTP.

This is a sound hexagonal/sidecar design. Location is a deployment decision,
not an inference-code decision. Requiring `ai_agent` and `ai_chat_agent` to
embed HTTP clients and servers would duplicate transport policy and weaken the
existing contract abstraction.

## Findings introduced or exposed by version 2

### 1. The declared chat dependency set is broader than the active dependency

The active chat implementation uses only
`API/deps/rag-subsystem/rag_search.json`. The checked-in dependency tree also
contains add, delete, bulk-add, synchronization, get-documents, ID-only search,
and a direct dispatcher `read_id` schema.

Because startup readiness is based on declared dependencies, `ai_chat_agent`
can be prevented from starting by APIs that its active chat request never
calls. This also causes the HTTP proxy to discover and project a broader
surface than the consumer needs.

**Impact:** availability and authorization are coupled to obsolete dependency
declarations, and the documented service boundary is less clear operationally
than it is in Python code.

**Recommendation:** reduce the active dependency manifest to `rag_search` plus
the common dependency-report endpoints. If legacy commands must remain, place
them behind an explicit compatibility profile rather than the default chat
runtime.

### 2. Default Compose still couples lifecycle and topology

`ai_chat_agent/compose-default.prod.yaml` includes
`ai_agent/compose-default.prod.yaml`. It also passes `VECTORDB_HOST` and
`VECTORDB_PORT`, and `api_generator.py` still forwards those arguments to
`agentic_rag.py`, although the active chat path does not use them.

The source and images are decoupled, but the default deployment still presents
chat plus the entire RAG stack as one composition. Independent placement is
possible through the sidecars, yet it is not represented by a checked-in RAG-
provider/REST and chat-consumer/proxy composition.

**Impact:** operators may infer that co-deployment is required, and stale
vector settings obscure which service owns Chroma.

**Recommendation:** remove unused vector arguments from the chat command and
environment, separate the base chat composition from the optional combined
stack, and add an explicit distributed overlay using `rest_api` and
`fs_api_proxy/http_proxy`.

### 3. Producer and consumer schemas can drift silently

`rag_search.json` is copied into both the producer API and the chat dependency
tree. The tool factory validates that `ParamsSchema` is a valid JSON Schema,
but it does not establish that the consumer copy is compatible with the live
provider schema. The schema also defines request parameters but no formal JSON
Schema for the response.

**Impact:** a producer can change required arguments, defaults, response
fields, or error semantics while the chat image continues to build against an
older copy. Failures then occur at startup or request time instead of during a
contract check.

**Recommendation:** make dependency schemas generated or synchronized from an
authoritative provider artifact, and add compatibility validation in CI. Add a
response schema covering the success and error envelopes and validate provider
responses before they become tool artifacts.

### 4. The public contract exposes storage-engine vocabulary

Parameter descriptions call scores “Chroma distance,” and collection regular
expressions expose the provider's current vector-store organization. These are
useful controls, but they make the API harder to implement with another vector
backend and give chat-level tool descriptions infrastructure-specific terms.

**Impact:** replacing Chroma or changing distance semantics becomes a public
contract migration even if the retrieval behavior is otherwise equivalent.

**Recommendation:** define a provider-neutral relevance/distance contract,
including ordering and bounds, or explicitly version this API as a Chroma-
specific expert search endpoint and add a simpler backend-neutral retrieval
endpoint for general consumers.

### 5. End-to-end boundary coverage is missing

The tool factory uses a generated stub executor. The `ai_agent` suite uses a
real Chroma service with mocked filesystem dependencies. The chat suite uses a
real model with a stub `rag_search` provider. These are valuable and correctly
scoped functional tests, but none proves that the two real services agree on
argument framing, default handling, response content, error behavior, and
source extraction.

The remote path also lacks a focused RAG scenario that traverses
`ai_chat_agent` → local proxy FIFO → HTTP → `rest_api` → real `ai_agent` and
back.

**Impact:** schema drift and transport-adaptation errors can pass all owning
component suites.

**Recommendation:** add one small real-service contract integration flow for
the local path and one for the HTTP bridge. Keep the existing component suites;
the new checks should complement rather than replace them.

### 6. The chat functional tester can mask failures during cleanup

The chat tester's `termination_handler` exits with status zero. Because it is
also registered for `EXIT`, it can replace the result accumulated from pytest
during normal shell termination.

**Impact:** a failing real-model chat check can be reported as a successful
container exit, weakening confidence in the most expensive v2 boundary test.

**Recommendation:** preserve the incoming exit status in the trap, disable the
trap before final exit, and make the tester container's exit code authoritative.

### 7. Model lifecycle limits chat concurrency efficiency

The generated chat executor launches `agentic_rag.py` per filesystem request,
and that script loads the GGUF model before invoking the agent. This isolates
requests but repeats model initialization and makes parallel filesystem
sessions contend for CPU and memory. The decoupling makes this issue more
visible because `ai_chat_agent` now has one clear responsibility whose runtime
can be optimized independently.

**Impact:** latency, memory pressure, and CPU utilization scale poorly with
concurrent chat requests even though retrieval is independently serviceable.

**Recommendation:** retain a long-lived model worker with a bounded request
queue and explicit concurrency policy, while keeping the public filesystem API
and `rag_search` tool contract unchanged.

## Findings inherited from version 1

The service split does not resolve storage and indexing risks identified in
`Review_v1.md`. They remain within `ai_agent` and `docs_dispatcher`, which is
the correct ownership location but not a resolution.

The most important inherited concerns are:

1. filesystem metadata authority must be enforced for existing SQL rows;
2. the active SQLite profile must be distinguished from an actual MySQL
   production profile;
3. ingestion compensation does not make cross-store writes crash-atomic;
4. SQL availability is still required to allocate IDs for new ingestion;
5. repeated text can still make chunk offsets ambiguous unless explicit
   offsets are supplied;
6. full synchronization still recomputes embeddings without content and model
   fingerprints;
7. sync still needs a stable snapshot or lease for concurrent mutation; and
8. authorization, tenant isolation, encryption, and least-privilege storage
   remain production requirements.

These are not regressions caused by v2. In fact, the new boundary makes their
owner clearer: storage and index correctness belong behind `ai_agent`, while
chat should receive only valid retrieval results or explicit errors.

## Transport assessment

The statement “the shared filesystem transport limits location independence”
would be incomplete and misleading for this repository. A shared filesystem is
required only for each service and its local transport sidecars, not
necessarily between the chat and RAG hosts.

The intended distributed path is:

> `ai_chat_agent` → local filesystem API → `http_proxy` → HTTP → `rest_api` →
> provider filesystem API → `ai_agent`

Accordingly, the architectural questions are:

- whether the distributed overlay is easy to compose and operate;
- whether HTTP and FIFO paths preserve parameter, timeout, content-type, and
  error semantics;
- whether local session correlation is retained correctly at the proxy
  boundary;
- whether dependency discovery exposes only the intended downstream APIs; and
- whether failure and readiness signals distinguish proxy, REST sidecar, RAG,
  Chroma, and dispatcher availability.

Those are integration and operability concerns. They do not invalidate the
filesystem API as the canonical service port.

## Recommended priorities

### Priority 0: trustworthy contract verification

1. Preserve chat functional-test failure exit codes.
2. Add response-schema validation and producer/consumer compatibility checks.
3. Add a real `ai_chat_agent` to real `ai_agent` contract test for the local
   path.

### Priority 1: complete deployment decoupling

1. Remove obsolete direct Chroma arguments and dependency declarations from
   the chat runtime.
2. Separate standalone chat, standalone RAG, and combined deployment
   compositions.
3. Add and test the distributed `http_proxy` plus `rest_api` overlay.

### Priority 2: runtime efficiency and observability

1. Keep the LLM loaded in a long-lived bounded-concurrency worker.
2. Measure retrieval latency, model-load latency, generation latency, tool
   errors, empty-result rates, and retry counts separately.
3. Propagate a trace/correlation identifier across chat, proxy, REST, RAG, and
   dispatcher logs without exposing internal credentials or document content.

### Priority 3: inherited data-plane correctness

Continue the version 1 correctness, recovery, security, and scaling priorities
inside `ai_agent` and `docs_dispatcher`: explicit chunk offsets, complete
metadata reconciliation, content/configuration fingerprints, deterministic
sync, least privilege, and authorization-aware retrieval.

## Final verdict

Version 2 chooses the right service boundary and implements the important part
of dependency inversion in code:

> document and vector ownership → standalone retrieval API → generated
> LangChain tool → grounded inference

Compared with version 1, it improves cohesion, reuse, hardware isolation,
failure policy, and provenance handling without weakening the authoritative
storage model. The filesystem API plus REST/proxy sidecars is a valid local-
first and remote-capable transport architecture; it should be retained.

The next work is not to merge the services or make them speak HTTP directly.
It is to finish the separation in deployment manifests, govern the copied API
contract, prove both local and bridged paths with real-service integration, and
optimize the chat model lifecycle. With those changes, the v2 decomposition is
a strong foundation for independently deployable retrieval and inference.
