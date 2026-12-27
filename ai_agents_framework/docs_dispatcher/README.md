# Document dispatcher

The dispatcher stores documents and chunks, tracks their metadata and exposes a
[filesystem API](API/) under `/api/api.pmccabe_collector.restapi.org/ai_agent_rag_dispatcher`.
Consumers share the API volume and call the dispatcher. Only the dispatcher needs
access to its metadata database.

## Compose ownership

| Owner | Responsibilities |
| --- | --- |
| Parent stack | Dispatcher service name, shared API volume, document and settings mounts, integration networks, logging and startup order of consumers |
| Dispatcher | Backend selection, database service and health check, credentials, private network, database storage and dispatcher readiness |

Each parent declares its dispatcher service locally. The development and production
files intentionally repeat these declarations so that the service names, mounts
and dependencies are visible where the stack is assembled.

Use both Compose directives when adding the dispatcher to a stack.

- `include` imports the dispatcher’s supporting services and top-level resources.
- `extends` copies the dispatcher service settings into the locally named service.
  It does not import referenced services, networks, volumes or secrets.

For example, the following configuration uses paths relative to
[`ai_agent/`](../ai_agent/). Mount the same `api` volume in the consumer.

```yaml
include:
  - ../docs_dispatcher/compose-dependencies.yaml

services:
  rag-doc-storage-dispatcher:
    extends:
      file: ../docs_dispatcher/compose-default.prod.yaml
      service: docs_dispatcher
    volumes:
      - api:/api
      - documents:/mnt/file_storage
      - settings:/etc/dispatcher

volumes:
  api:
  documents:
  settings:
```

A consumer that needs the dispatcher at startup can depend on its local service
name with `condition: service_healthy`. The dispatcher waits for PostgreSQL and
synchronizes metadata before publishing its API readiness file. The shared
[service definitions](compose-dispatcher-base.yaml) provide the database
connection settings and readiness check. Source builds inherit the repository’s
proxy settings through `proxy-base`.

## Choose a deployment

| Use case | Include | Example parent |
| --- | --- | --- |
| Persistent storage | [compose-dependencies.yaml](compose-dependencies.yaml) | [Agent](../ai_agent/compose-default.prod.yaml) |
| Disposable database with test credentials | [compose-dependencies.test.yaml](compose-dependencies.test.yaml) | [Agent functional tests](../ai_agent/test/compose-functional.prod.yaml) |
| Prebuilt images and generated credentials | [compose-dependencies.packaged.yaml](compose-dependencies.packaged.yaml) | [Packaged RAG](../../Dood/persistent_Agentic_RAG/stack.yaml) |

The agent test files declare their own volume permissions helper. The packaged
stack extends `dispatcher-packaged` and supplies the image and shared mounts.
All included resources share the parent Compose project. Include the dependency
file once per project.

## Run the dispatcher on its own

Run these commands from the repository root with Docker Compose v2. The
[production entrypoint](compose-default.prod.yaml) already includes its
dependencies. It expects an external API volume. For a fresh local setup, create
it before starting the service.

```sh
docker volume create api.pmccabe_collector.restapi.org
file=ai_agents_framework/docs_dispatcher/compose-default.prod.yaml
docker compose -f "$file" config --quiet
docker compose -f "$file" up --build --wait
docker compose -f "$file" ps
```

For development, [compose-default.dev.yaml](compose-default.dev.yaml) mounts the
source tree at `/package`. To supply an existing external settings volume at
`/etc/dispatcher`, use [compose-cfg.prod.yaml](compose-cfg.prod.yaml).

**Before using existing data**, back up the document and database volumes and
verify the mount at `/mnt/file_storage`. Startup synchronization removes index
entries for missing files. The bundled credentials are public development
examples. See the [backend guide](sources/backend/dispatcher/README.md#postgresql)
for credential overrides, storage and upgrade instructions.

## Validate changes

Run `config --quiet` on each parent you change. To check the agent’s dispatcher
and its dependencies without starting inference, use a separate test project.

```sh
file=ai_agents_framework/ai_agent/test/compose-functional.prod.yaml
docker compose -p dispatcher-check -f "$file" config --quiet
docker compose -p dispatcher-check -f "$file" up --build --wait ai_agent_docs_dispatcher
docker compose -p dispatcher-check -f "$file" ps --all
docker compose -p dispatcher-check -f "$file" down --volumes
```

Use `down --volumes` only for disposable test projects.

## Functional tests

Both runs use `docs-dispatcher-functional-tester`. The normal suite calls the
eight filesystem endpoints and checks shared document storage, byte ranges,
batch responses, deletion and synchronization. The
[recovery overlay](tests/functional/recovery/compose.yaml) seeds a legacy
PostgreSQL table and matching document before startup. Its tests verify
upgrades, source ownership, cleanup after partial writes, and deletion retries
through the same API. A bounded temporary document volume and a one-shot
database fault make these failures reproducible.

From the repository root, run each configuration with its own disposable project.
For each run, capture logs and tester status before removing its volumes.

```sh
dir=ai_agents_framework/docs_dispatcher
docker compose -p dispatcher-api-test -f "$dir/compose-functional.prod.yaml" config --quiet
docker compose -p dispatcher-api-test -f "$dir/compose-functional.prod.yaml" up --build --abort-on-container-exit --exit-code-from docs-dispatcher-functional-tester
docker compose -p dispatcher-api-test -f "$dir/compose-functional.prod.yaml" down --volumes

dispatcher_recovery() {
    docker compose -p dispatcher-recovery-test -f "$dir/compose-functional.prod.yaml" \
        -f "$dir/tests/functional/recovery/compose.yaml" "$@"
}
dispatcher_recovery config --quiet
dispatcher_recovery up --build --abort-on-container-exit --exit-code-from docs-dispatcher-functional-tester
dispatcher_recovery down --volumes
```
