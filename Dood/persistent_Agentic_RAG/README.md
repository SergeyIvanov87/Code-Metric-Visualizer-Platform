# Persistent Agentic RAG (PA_RAG) using Docker out of Docker

From the repository root, run:

```sh
./Dood/persistent_Agentic_RAG/launch.sh
```

Requires Docker Engine with BuildKit/buildx, Compose v2 with `up --wait`, Linux/amd64, `flock` for the launcher, and enough disk and memory for the chosen inference backend. The first launch builds and bundles the framework images in the controller. Builds require Internet access.

Set `FS_API_VOLUME` to share a specific Docker named volume for the filesystem API.

```sh
FS_API_VOLUME=my-filesystem-api ./Dood/persistent_Agentic_RAG/launch.sh
```

The default is `persistent-rag-api`. Docker reuses that volume if it exists and creates it otherwise. Use the same setting for later commands. Mount the named volume in filesystem API consumers at `/api`. Application paths start at `/api/api.pmccabe_collector.restapi.org/`. The initializer gives shared group 23456 write access to the volume root.

The socket proxy mounts `/var/run/docker.sock` by default. If your local Docker daemon uses a different Unix socket, set `DOCKER_SOCKET_PATH` to its absolute filesystem path. Use the same value for later launcher commands. A 503 from the proxy means it could not connect to its Docker backend. Check that the selected path is a socket on the Docker host and that the proxy can access it.

```sh
docker_endpoint=${DOCKER_HOST:-$(docker context inspect --format '{{.Endpoints.docker.Host}}')}
# For a local unix:// endpoint, strip the scheme to get the socket path.
DOCKER_SOCKET_PATH="${docker_endpoint#unix://}" ./Dood/persistent_Agentic_RAG/launch.sh up
```

```sh
./Dood/persistent_Agentic_RAG/launch.sh build # rebuild after source changes
./Dood/persistent_Agentic_RAG/launch.sh logs
./Dood/persistent_Agentic_RAG/launch.sh down
```

## Start the controller with direct socket access

`launch-direct.sh` supports the same `build`, `up`, `logs`, and `down` commands as `launch.sh`. It adds `compose.direct.yaml`, which mounts the host Docker socket directly in the controller. This mode requires Docker Compose v2 with `!reset` support. If the stack is already running through the proxy, bring it down with `launch.sh down` before switching.

For a rootless socket at `/run/user/1000/docker.sock`, run the following from the repository root.

```sh
export DOCKER_SOCKET_PATH=/run/user/1000/docker.sock
./Dood/persistent_Agentic_RAG/launch-direct.sh up
./Dood/persistent_Agentic_RAG/launch-direct.sh logs
./Dood/persistent_Agentic_RAG/launch-direct.sh down
```

Direct access gives the controller the full Docker API permissions of that daemon. The controller can send commands that create or remove containers even with a read-only socket mount.

## How DooD builds and starts PA_RAG

Docker-out-of-Docker (DooD) means that a container uses the host's existing Docker daemon to launch other containers. In PA_RAG, that container is the **controller**. It carries the application images and the instructions for starting them. The application containers run alongside the controller on the same host.

### 1. Start with the source repository

Run an explicit build from the repository root.

```sh
./Dood/persistent_Agentic_RAG/launch.sh build
```

The launcher asks Compose to merge the base configuration with any overrides and expand variables. It reads two settings from the `rag` service, which is the controller.

- `image` gives the finished controller its image name and tag. The default is `persistent-rag/controller:local`.
- `LLM_BACKEND` selects how to build `ai_chat_agent`. It defaults to `cpu` and also accepts `nvidia` and `intel`.

### 2. Build the application images

The launcher builds `ai_agent` for ingestion and retrieval, `ai_chat_agent` for LLM inference, and the supporting images for document storage, Chroma, uploads, REST, and HTTP routing. It also pulls PostgreSQL 16 and Envoy.

`LLM_BACKEND` sets the build options for the chat image. For example, an NVIDIA build compiles the chat image with CUDA support and packages the matching inference configuration. While the launcher assembles the package, `flock` makes a second build from the same directory wait so the two builds can safely share the same output paths.

### 3. Package everything into the controller

The launcher saves the application images into `images.tar`. The DooD Dockerfile copies that archive, the internal Compose files, the startup script, and a record of the selected backend into the controller image. The controller image now carries the whole application stack. The Qwen and embedding model weights download separately on first use.

### 4. Start the controller and let it launch the stack

```sh
./Dood/persistent_Agentic_RAG/launch.sh up
```

The launcher checks whether the local controller image matches the requested backend and builds it if needed. The outer Compose file starts the Docker socket proxy and waits for it to reach the daemon before starting the controller. The controller sends its Docker requests through that proxy.

```mermaid
flowchart LR
    C["PA_RAG controller"] --> P["Docker socket proxy"]
    P --> D["Host Docker daemon"]
    D --> S["Application containers"]
```

The controller loads the bundled images into the host daemon and applies its internal Compose configuration. That starts the application containers, connects their network, and attaches their storage. Both agents share the filesystem API volume mounted at `/api`. The controller reports ready once the internal stack passes its startup checks.

### 5. Serve requests and preserve data

The dispatcher stores metadata and allocates IDs in PostgreSQL on a private
network. The initializer generates a random password on first launch. Keep the
`dispatcher-credentials` and `dispatcher-postgres-data` volumes together across
restarts. The dispatcher rebuilds its index from the `documents` volume before
it reports readiness.

Clients can reach Envoy on port `8080` or the REST API directly on port `5000`. Uploads go to `ai_agent`, which stores and indexes documents. Chat requests go to `ai_chat_agent`, which retrieves context through the RAG API and uses the LLM to generate an answer.

When you stop the controller, it removes the application containers and their network. The named volumes preserve the documents, Chroma index, and downloaded chat models for the next launch.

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

The public Compose file runs the controller and `tecnativa/docker-socket-proxy`. The controller loads its images and creates the sibling containers, backend network, and named storage volumes. `ai_agent` handles ingestion and retrieval with Chroma, the dispatcher, and the uploader. `ai_chat_agent` uses those filesystem APIs and stores downloaded Qwen models under `/assets/models`. The dispatcher keeps files in the `documents` volume and indexes their metadata in PostgreSQL. Chroma persists its index at `/mnt/chroma`.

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
