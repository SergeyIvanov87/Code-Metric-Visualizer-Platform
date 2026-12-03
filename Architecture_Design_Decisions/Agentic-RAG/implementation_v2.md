# Agentic RAG implementation, version 2: decoupled retrieval and chat

## Status and scope

This document describes the version 2 boundary between the non-agentic RAG
service in `ai_agents_framework/ai_agent` and the inference service in
`ai_agents_framework/ai_chat_agent`. It focuses on ownership, communication,
failure behavior, deployment, and verification of that boundary.

Version 2 retains the document-storage and indexing model described in
[`implementation_v1.md`](implementation_v1.md): `docs_dispatcher` owns access to
authoritative document content, the SQL layer mirrors structural metadata and
allocates IDs, and Chroma is a rebuildable semantic index. The architectural
change is that retrieval and answer generation are no longer implemented by a
single agent process.

## Architectural decision

1. **`ai_agent` is the standalone RAG subsystem.** It owns ingestion,
   deletion, synchronization, embedding, vector search, score filtering, and
   resolving accepted chunk IDs through `docs_dispatcher`. It does not own a
   chat model or generate answers.
2. **`ai_chat_agent` is the inference and orchestration subsystem.** It owns
   model loading, prompts, LangChain agent execution, mandatory retrieval, and
   the final answer. It does not import Chroma, load an embedding model, or read
   documents through `docs_dispatcher` on its active execution path.
3. **The services communicate through the versioned `rag_search` API.** The
   producer schema is `ai_agent/API/rag_search.json`; the consumer carries the
   corresponding dependency schema at
   `ai_chat_agent/API/deps/rag-subsystem/rag_search.json`.
4. **A generic tool factory adapts the API contract to LangChain.** Chat code
   supplies the schema path, filesystem API mount, and session prefix. The
   factory validates `ParamsSchema`, constructs a LangChain tool, serializes
   typed arguments, executes the filesystem query, and returns both
   model-visible JSON and the original response artifact.
5. **The filesystem API is the canonical local service protocol.** Co-located
   deployments communicate through the shared API volume. Distributed
   deployments preserve the same consumer contract by placing
   `fs_api_proxy/http_proxy` beside `ai_chat_agent` and `rest_api` beside
   `ai_agent`; the proxy projects the missing local filesystem API onto the
   remote HTTP endpoint.
6. **Retrieval failure cannot silently become an ungrounded answer.** Chat
   forces the initial `rag_search` tool call. A failed tool call is retried once;
   after two errors, the request fails instead of asking the model to answer
   from memory.

## Component and ownership model

```mermaid
flowchart LR
    Client["Client"] -->|"chat request"| Chat["ai_chat_agent"]
    Chat -->|"LangChain rag_search tool"| Contract["rag_search v1 contract"]
    Contract -->|"filesystem API locally<br/>or HTTP bridge remotely"| RAG["ai_agent"]

    RAG -->|"embed query and search"| Chroma[("Chroma vector index")]
    RAG -->|"read accepted chunk IDs"| Dispatcher["docs_dispatcher"]
    Dispatcher --> FS[("authoritative document filesystem")]
    Dispatcher --> SQL[("SQL metadata index")]

    RAG -->|"documents with IDs, scores, and content"| Contract
    Contract -->|"tool content and artifact"| Chat
    Chat -->|"answer and verified source IDs"| Client
```

| Component | Owns | Explicitly does not own |
| --- | --- | --- |
| `ai_agent` | Document ingestion and deletion, synchronization, embeddings, Chroma queries, distance filtering, collection selection, dispatcher-backed content resolution | LLM loading, prompt policy, answer generation |
| `ai_chat_agent` | LLM runtime, inference configuration, agent middleware, tool invocation, grounded-answer policy, response envelope | Chroma clients, embedding models, dispatcher reads, document persistence |
| `tool_factory` | Schema-to-tool adaptation and filesystem API request execution | RAG semantics, model policy, service-specific response generation |
| `docs_dispatcher` | Storage-backend boundary and document/chunk reads and writes | Semantic ranking and answer generation |
| `rest_api` | Generic HTTP exposure of live filesystem APIs | RAG or chat business logic |
| `fs_api_proxy/http_proxy` | Consumer-side projection of missing filesystem dependencies onto HTTP | Retrieval and inference business logic |

## The `rag_search` contract

The contract is defined by a JSON API schema with these fields:

- `Method`: `GET`;
- `Query`: `api.pmccabe_collector.restapi.org/ai_agent/rag/search/v1`;
- `Content-Type`: `application/json`;
- `Params`: filesystem-API defaults;
- `ParamsSchema`: the typed JSON Schema exposed to LangChain; and
- `Description`: text used as the generated tool description.

The required `search` argument is the semantic query. Optional arguments bound
the inclusive Chroma distance range, cap the total result count, and include or
exclude collections by regular expression. Lower scores represent closer
matches.

A successful response has this logical shape:

```json
{
  "error_code": 0,
  "error_msg": "success",
  "collections": ["collection-name"],
  "count": 1,
  "documents": [
    {
      "collection": "collection-name",
      "id": "123",
      "score": 0.125,
      "content": "Retrieved document chunk"
    }
  ]
}
```

`ai_agent` returns content as part of each accepted document. Consequently,
`ai_chat_agent` does not need a second dispatcher call and does not receive
Chroma connection details as part of the retrieval contract.

## Local communication path

In the co-located deployment, both services mount the same filesystem API
volume. Communication proceeds as follows:

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant Chat as ai_chat_agent
    participant Tool as generated rag_search tool
    participant API as shared filesystem API
    participant RAG as ai_agent
    participant Vector as Chroma
    participant Dispatcher as docs_dispatcher

    User->>Chat: chat(system prompt, user prompt)
    Chat->>Chat: load model and force initial retrieval
    Chat->>Tool: invoke typed search arguments
    Tool->>Tool: serialize values and create unique inner session ID
    Tool->>API: write newline-framed request to exec FIFO
    API->>RAG: run rag_search.py for the request
    RAG->>RAG: embed search once
    RAG->>Vector: query selected collections
    Vector-->>RAG: chunk IDs and distances
    RAG->>RAG: rank, filter, and cap results
    RAG->>Dispatcher: read accepted chunk IDs
    Dispatcher-->>RAG: chunk content
    RAG-->>API: JSON result on the session result FIFO
    API-->>Tool: correlated response
    Tool-->>Chat: JSON content plus full artifact
    Chat->>Chat: generate answer from retrieved content
    Chat-->>User: response and verified source_ids
```

The tool factory generates a request-specific session ID from the outer session
prefix, hostname, and a UUID. It uses `APIQueryInterruptible` to pair the
request with its result FIFO and decodes JSON according to the schema content
type. A provider response with a nonzero `error_code` becomes a failed tool
call.

LangChain receives the response twice for different purposes:

- the JSON string is the model-visible tool content; and
- the original decoded object is the tool artifact used by application code.

After inference, `ai_chat_agent` derives `source_ids` only from successful
`rag_search` tool artifacts. IDs invented in model prose are therefore not
promoted into the machine-readable response envelope.

## Remote communication path

The filesystem API is optimized for services sharing a host or compatible
volume. Version 2 does not require the two business services to remain on the
same host because the repository contains transport sidecars that preserve the
contract across an HTTP boundary.

```mermaid
flowchart LR
    subgraph ChatNode["Chat node"]
        Chat["ai_chat_agent"]
        Proxy["fs_api_proxy/http_proxy sidecar"]
        LocalAPI[("local filesystem API")]
        Chat --> LocalAPI
        Proxy --> LocalAPI
    end

    subgraph RagNode["RAG node"]
        Rest["rest_api sidecar"]
        RemoteAPI[("provider filesystem API")]
        RAG["ai_agent"]
        Rest --> RemoteAPI
        RAG --> RemoteAPI
    end

    Proxy -->|"HTTP method, route, and parameters"| Rest
```

The proxy watches the upstream consumer's `unmet_dependencies` API. For the
configured downstream service, it materializes local filesystem API nodes for
the missing schemas. When `ai_chat_agent` writes a normal FIFO request, the
generated proxy executor converts the schema method, query path, and arguments
to an HTTP request. The `rest_api` sidecar on the RAG node restores the provider
schema from its local API volume, invokes `ai_agent` through that local
filesystem API, and returns the HTTP response. The proxy then publishes that
response on the chat node's local result FIFO.

This preserves dependency inversion:

- `ai_chat_agent` continues to depend on the `rag_search` contract, not on a
  network address or HTTP client;
- `ai_agent` continues to publish a filesystem API and does not acquire chat or
  remote-transport code; and
- deployment selects local or remote transport through sidecar composition.

The current combined `compose.rag-agent.yaml` uses the co-located shared-volume
path. A distributed deployment must compose and configure the HTTP proxy and
REST sidecar explicitly; the existence of the bridge does not by itself create
that topology.

## Retrieval and answer policy

`agentic_rag.py` creates one generated tool named from the schema filename,
`rag_search`. Middleware forces that tool on the first model call because some
models do not reliably choose tools automatically.

The state transition is:

```mermaid
stateDiagram-v2
    [*] --> RetrievalRequired
    RetrievalRequired --> Retrieved: successful ToolMessage
    RetrievalRequired --> RetryRequired: failed ToolMessage
    RetryRequired --> Retrieved: successful retry
    RetryRequired --> Failed: second failed ToolMessage
    Retrieved --> Answered: model uses returned content
    Failed --> [*]: refuse ungrounded generation
    Answered --> [*]
```

A successful empty result is distinct from a transport or provider error. It
permits the model to produce the configured “no relevant information” answer.
An error response is not evidence and cannot authorize answer generation.

## Startup and dependency discovery

Both services copy their API schemas into a writable generated directory,
canonicalize dependency schemas, create command and provider APIs, and start
filesystem API management. Unless dependency checks are disabled explicitly,
startup waits for declared dependency APIs before reporting readiness.

`ai_agent` declares its dispatcher and upload dependencies and connects to
Chroma through its vector-database configuration. `ai_chat_agent` publishes
`chat/v1` and declares downstream schemas under `API/deps`. The active chat
code uses only the `rag_search` dependency, although the checked-in dependency
tree still contains additional RAG and dispatcher schemas retained from the
earlier coupled implementation.

## Deployment consequences

The split permits different runtime images and hardware profiles:

- `ai_agent` installs Chroma, text splitting, tokenization, and embedding
  dependencies, but no chat model runtime;
- `ai_chat_agent` installs LangChain and `llama-cpp-python`, mounts the model
  volume, and selects CPU, NVIDIA, or Intel Vulkan inference configuration;
- the two services can be restarted, profiled, and scaled according to
  different resource bottlenecks; and
- additional consumers can reuse `rag_search` without embedding an LLM.

The current chat Compose file includes the RAG Compose file as a convenience
and still carries legacy `VECTORDB_HOST` and `VECTORDB_PORT` variables. These
settings are not used by the active `agentic_rag.py` retrieval path and are
transitional deployment artifacts rather than part of the v2 service contract.

## Verification boundaries

The implementation has three focused functional-test boundaries:

1. the tool-factory suite reads schemas from its `API` directory, creates real
   LangChain tools, starts generated filesystem API servers with stub
   executors, invokes the tools, and checks both forwarded typed arguments and
   returned content/artifacts;
2. the `ai_agent` suite exercises the public RAG APIs against a real Chroma
   service and mocked dispatcher dependencies, including ranked `rag_search`
   results and content resolution; and
3. the `ai_chat_agent` suite runs the real local model while a schema-driven
   `rag_search` dependency stub returns deterministic retrieved content or an
   empty result.

These suites verify each side of the contract independently. They do not yet
constitute a single test in which a real `ai_chat_agent` request crosses the
public contract into a real `ai_agent` and returns through either the local
shared-volume path or the HTTP proxy/REST bridge.

## Relationship to version 1

Version 1's durable ownership and recovery direction remain unchanged:

> authoritative filesystem → SQL metadata reconciliation → Chroma
> reconciliation → ID-based content resolution

Version 2 adds a service boundary after content resolution:

> standalone retrieval result → typed tool artifact → grounded inference

In version 1, the RAG agent diagram placed the LLM, query embedding, Chroma
lookup, and dispatcher read in one logical component. In version 2, the query
embedding, Chroma lookup, and dispatcher read stay together in `ai_agent`,
while the LLM consumes their result through a public API. The split therefore
does not move storage authority into the chat process or expose Chroma as a
chat dependency.

## Implementation map

| Concern | Implementation |
| --- | --- |
| Producer retrieval schema | `ai_agents_framework/ai_agent/API/rag_search.json` |
| Consumer dependency schema | `ai_agents_framework/ai_chat_agent/API/deps/rag-subsystem/rag_search.json` |
| Query embedding, collection selection, ranking, filtering, and content reads | `ai_agents_framework/ai_agent/sources/rag_search.py` |
| RAG filesystem API executor generation | `ai_agents_framework/ai_agent/sources/api_generator.py` |
| Chat model, mandatory retrieval, answer invocation, and verified source IDs | `ai_agents_framework/ai_chat_agent/sources/agentic_rag.py` |
| Chat filesystem API executor generation | `ai_agents_framework/ai_chat_agent/sources/api_generator.py` |
| Schema-to-LangChain adaptation | `ai_agents_framework/tool_factory/langchain/filesystem_api_tool.py` |
| Session-aware filesystem request execution | `ai_agents_framework/tool_factory/common/file_system_api_executor.py` |
| Generic filesystem-to-HTTP provider | `rest_api` |
| Consumer-side filesystem-to-HTTP projection | `fs_api_proxy/http_proxy` |
| Co-located full-stack composition | `ai_agents_framework/compose.rag-agent.yaml` |
| Tool-factory functional coverage | `ai_agents_framework/tool_factory/langchain/tests/functional` |
| Retrieval-provider functional coverage | `ai_agents_framework/ai_agent/tests/functional` |
| Chat-consumer functional coverage | `ai_agents_framework/ai_chat_agent/tests/functional` |
