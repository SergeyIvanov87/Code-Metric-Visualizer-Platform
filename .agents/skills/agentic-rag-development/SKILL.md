---
name: agentic-rag-development
description: Use when changing document dispatcher backends, chunk storage, document add/delete, Chroma reconciliation, retrieval, filesystem API wrappers, or agent inference configuration.
---

# Develop the agentic RAG pipeline

Use the [RAG source map](../../../HowTo/Agent-Repository-Map.md#agentic-rag) to locate the stage that owns the bug.

1. Trace document operations through `ai_agents_framework/ai_agent/sources/fs_api_wrappers.py`, dispatcher entrypoints in `ai_agents_framework/docs_dispatcher/sources`, backend modules, and the vector store. Preserve document IDs versus chunk IDs and their metadata relationships. Keep the agent's `API/deps` schemas aligned with the external filesystem APIs it calls; `sources/init.sh` exposes dependency reports and checks readiness before declaring the service ready. Startup runs as the service user and writes generated artifacts to `/mnt/generated`, not the source mount. Services and testers keep distinct users and communicate through the public FIFO permissions; mutation-based outage checks use tester-owned fixtures. Chroma's HTTP readiness is outside this filesystem dependency check.
2. For backend changes, read `backend/dispatcher/config.py` and [backend configuration](../../../ai_agents_framework/docs_dispatcher/sources/backend/dispatcher/README.md). The dispatcher opens access/store interfaces from the selected aggregator; top-level scripts invoke their application methods directly. The `postgresql_persistent` composition pairs SQL access with persistent file storage. Its named specification selects PostgreSQL. The bundled `current` and legacy `mysql_persistent` specifications retain SQLite. Refer to secret paths without printing their contents. For backend selection and filesystem ownership, follow [dispatcher maintenance](../docs-dispatcher/SKILL.md): shared schemas and utilities belong to `interfaces/access` and `interfaces/store`; SQL and payload implementations belong to `interfaces_impl/access/postgresql` and `interfaces_impl/store/persistent`. The aggregator only binds implementations. Scripts depend on the interfaces rather than concrete implementations or storage operations helpers.
3. For reconciliation, read `rag_sync.py` and the legacy focused check at `ai_agent/test/unit/cases/test_rag_sync.py`, then verify public behavior through `ai_agent/tests/functional`. Validate source pages and duplicate chunk IDs, preserve stable chunk metadata, and delay deletion of stale Chroma IDs until source enumeration succeeds. A failed or incomplete page must not be interpreted as an empty authoritative source. Preserve partial-progress error reporting.
4. ID selections permit only ASCII digits, commas and hyphens, without whitespace, and use terminated inclusive ranges such as `1-5,7`; pass compact selections through API adapters and expand them only inside backend operations. Missing IDs are returned in `not_found` without failing the batch. Scalar `read_id` responses and `get_docs` pagination retain their existing contracts; see [backend ID selections](../../../ai_agents_framework/docs_dispatcher/sources/backend/dispatcher/README.md#id-selections).
5. For add/delete behavior, trace `rag_add.py`, `rag_delete.py`, and dispatcher storage operations. Use separate dispatcher `put_doc` (URI) and `put_doc_data` (inline) schemas, mirrored under agent `API/deps`. Preserve wrapper distinctions between inline textual document data and URI input. URI insertion carries `preserveOriginal=1` by default; HTTP ingestion explicitly forces `0`, which bulk workers forward to each single-file query. Verify both document storage and embeddings; deleting one does not prove deletion of the other.
6. For inference changes, read `ai_agents_framework/ai_chat_agent/sources/inference_config.py`, the JSON profiles under `ai_chat_agent/config`, the CPU functional stack, and the NVIDIA/Vulkan Compose profiles. There is no current `ai_chat_agent/test/unit/cases` suite or `compose-unit.test.yaml`; do not rely on commands that reference them. Treat legacy Chroma, dispatcher, dependency-path, and unit-test statements in the chat README as historical and verify behavior against current source, Compose files, and CI. CPU, NVIDIA, and Intel Vulkan use different build/runtime requirements. GPU profiles must validate device/backend availability; do not silently fall back to CPU. Each replica loads its own model and cache.
7. Test public `ai_agent` behavior through [AI agent functional testing](../ai-agent-functional-testing/SKILL.md), then extend coverage with real-service integration tests where needed. Use [test diagnostics](../container-test-diagnostics/SKILL.md) for execution. Mocked dependencies do not establish live downstream database, model, or GPU readiness.

## Focused checks

Executable tests must belong to the owning testing container and be registered
through its Dockerfile and `init.sh`. Do not create standalone tests in
service-level test roots or invoke pytest/test scripts directly. Register any
legacy wrapper, reconciliation, deletion, or inference checks with the owning
tester before execution. Use the Compose-provided services rather than creating
an extra web application for HTTP checks.

Do not add new unit tests outside the functional-testing boundary. Keep the existing legacy `ai_agent/test/unit` directory in place for now, but do not treat it as the authoritative public test boundary or expand it. If a new test is required, extend the functional cases using [AI agent functional testing](../ai-agent-functional-testing/SKILL.md). Integration testing may extend those cases with real downstream services.

Follow [container test diagnostics](../container-test-diagnostics/SKILL.md) to
launch the container entrypoint. For an agent-local reproduction, create a
temporary Python environment, reproduce dependencies and staging from the
tester Dockerfile, and execute its `init.sh` with the declared arguments.

## Architecture references

For storage ownership, ingestion, retrieval, or recovery changes, read:

- [Agentic RAG implementation v1](../../../Architecture_Design_Decisions/Agentic-RAG/implementation_v1.md): filesystem content authority, SQL metadata/ID allocation, Chroma as a derived index, chunk byte ranges, ingestion rollback, and filesystem-to-SQL-to-Chroma recovery ordering. It includes diagrams and an implementation map.
- [Architecture review](../../../Architecture_Design_Decisions/Agentic-RAG/Review_v1.md): qualifications to that model, including cross-store transaction gaps, existing-record metadata synchronization, repeated-text chunk offsets, and full-sync embedding costs. Use its findings as investigation leads and failure-test scenarios, not proof that every issue is still present.

Verify the described behavior against current backend configuration, storage code, and tests. In particular, do not infer database engine or transactional guarantees from the implementation document's use of “MySQL.” Encryption and other future recommendations are not implemented guarantees. These records do not specify GPU configuration; use the runtime guidance above for inference-only changes.

## Completion

State which storage stages changed, how consistency is retained on failure, and which checks used mocks versus running services. Report hardware-dependent checks as unverified if hardware is unavailable.

Agent insertion is likewise split into `rag_add`/`rag_add.py` for URI input and
`rag_add_data`/`rag_add_data.py` for inline data. Keep their processors, CLIs, and generated scripts independent. Share only small helpers such as `document_splitter.split_document`, `rag_chroma.insert_embeddings`, and `rag_chunks.attach_chunks`. Keep bulk query discovery restricted to the URI endpoint. The HTTP ambassador stages single-file uploads and invokes only the URI endpoint. Insertion CLI options retain the `-` prefix; `doc_data` remains a stdin payload. Optional `-filename` on `rag_add_data` is preserved as storage/SQL `file_uri`, or defaults to UTC `YYYY-MM-DD:HH:MM:SS_<doc_type>` when omitted.
