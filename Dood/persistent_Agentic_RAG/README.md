# Persistent Agentic RAG (PA_RAG) using Docker out of Docker

From the repository root, run:

```sh
./Dood/persistent_Agentic_RAG/launch.sh
```

Requires Docker Engine with BuildKit/buildx, Compose v2 with `up --wait`, Linux/amd64, Python 3 and `flock` for the launcher, and enough disk and memory for the chosen inference backend. The first launch builds and bundles the framework images in the controller. Builds require Internet access.

Set `FS_API_VOLUME` to share a specific Docker named volume for the filesystem API.

```sh
FS_API_VOLUME=my-filesystem-api ./Dood/persistent_Agentic_RAG/launch.sh
```

The default is `persistent-rag-api`. Docker reuses that volume if it exists and creates it otherwise. Use the same setting for later commands. Mount the named volume in filesystem API consumers at `/api`. Application paths start at `/api/api.pmccabe_collector.restapi.org/`. The initializer gives shared group 23456 write access to the volume root.

```sh
./Dood/persistent_Agentic_RAG/launch.sh build # rebuild after source changes
./Dood/persistent_Agentic_RAG/launch.sh logs
./Dood/persistent_Agentic_RAG/launch.sh down
```

## Choose the chat inference backend

`LLM_BACKEND` defaults to `cpu` and accepts `cpu`, `nvidia`, or `intel`. It is a build argument in both the DooD `Dockerfile` and `compose.yaml`. The launcher reads the resolved `rag.build.args.LLM_BACKEND` value, builds `ai_chat_agent` for that backend, and bundles its image with the matching inference profile and device settings.

```sh
LLM_BACKEND=nvidia ./Dood/persistent_Agentic_RAG/launch.sh build
LLM_BACKEND=nvidia ./Dood/persistent_Agentic_RAG/launch.sh up
```

NVIDIA requires a compatible host driver and NVIDIA Container Toolkit. Intel uses Vulkan and takes `INTEL_RENDER_DEVICE` (default `/dev/dri/renderD128`) and `INTEL_RENDER_GID` from the deployment host.

```sh
LLM_BACKEND=intel INTEL_RENDER_GID="$(stat -c '%g' /dev/dri/renderD128)" \
  ./Dood/persistent_Agentic_RAG/launch.sh up
```

A Compose override can select the backend and give its controller a separate image tag. For example, save this as `compose.nvidia.yaml`.

```yaml
services:
  rag:
    image: persistent-rag/controller:nvidia
    build:
      args:
        LLM_BACKEND: nvidia
```

Pass the base file first and use the launcher to assemble the image bundle.

```sh
COMPOSE_FILE=Dood/persistent_Agentic_RAG/compose.yaml:compose.nvidia.yaml \
  ./Dood/persistent_Agentic_RAG/launch.sh build
COMPOSE_FILE=Dood/persistent_Agentic_RAG/compose.yaml:compose.nvidia.yaml \
  ./Dood/persistent_Agentic_RAG/launch.sh up
```

To deploy independently of this repository, transfer the built controller image using Docker save/load and the Compose file or files that select its tag. Run `docker compose up -d --no-build` with those files. The controller carries the selected backend, sibling images, and internal Compose files.

## Services and upgrades

The public Compose file runs the controller and `tecnativa/docker-socket-proxy`. The controller loads its images and creates the sibling containers, backend network, and named storage volumes. `ai_agent` handles ingestion and retrieval with Chroma, the dispatcher, and the uploader. `ai_chat_agent` uses those filesystem APIs and stores downloaded Qwen models under `/assets/models`. The dispatcher uses its image-bundled SQLite configuration and keeps the database and stored files in the `documents` volume. Chroma persists its index at `/mnt/chroma`.

The gateway controller discovers REST API and ambassador routes before Envoy starts. The ambassador publishes the upload routes under `/ai_agent/rag/` and chat under `/ai_chat_agent/chat/v1`. Envoy is published on port 8080 and REST on port 5000. The Docker API and ambassador are reachable only on their internal networks. The stack uses Docker's default logging driver.

Application containers cannot join the private control network or access the socket proxy. Only the proxy mounts the host socket. API categories needed for container/image/network/volume lifecycle and POST are enabled; build, exec, auth, secrets, and swarm operations are disabled. This reduces exposed API surface but is not a full security boundary: container creation and image import are powerful host-level permissions, and a read-only socket mount does not make API operations read-only. Treat the controller and proxy as trusted components.

Stopping the controller removes its siblings and network while preserving named volumes. The controller reconciles the stack periodically. The fixed `persistent-rag` project name supports one deployment per Docker daemon. The first embedding and chat requests download their model weights from Hugging Face. The production agents use the code from their images and regenerate their filesystem API schemas in temporary storage.

When upgrading a deployment indexed with `all-MiniLM-L6-v2`, pause ingestion and chat, stop the old controller, and back up the document and Chroma volumes. Rebuild and start PA_RAG with the same `FS_API_VOLUME`. In the REST API on port 5000, run `PUT /api.pmccabe_collector.restapi.org/ai_agent/rag/sync/v1` and wait for successful completion. This re-embeds the stored chunks with `BAAI/bge-small-en-v1.5`. Resume traffic after verifying search results against the new index.

## CI and functional tests

`.github/workflows/dood_ai_persistent_agentic_rag.yml` builds the CPU controller once and loads that artifact into a fresh daemon to verify stack readiness and the discovered Envoy routes. Separate jobs run the existing functional testers with their own fixture volumes.

```sh
docker compose -f ai_agents_framework/ai_agent/compose-functional.test.yaml \
  up --build --abort-on-container-exit --exit-code-from ai_agent-functional-tester
docker compose -f ai_agents_framework/ai_chat_agent/compose-functional.test.yaml \
  up --build --abort-on-container-exit --exit-code-from ai-chat-agent-functional-tester
docker compose -f ai_agents_framework/ai_agent_http_ambassador/tests/functional/compose.yaml \
  up --build --abort-on-container-exit --exit-code-from http-upload-tester
```
