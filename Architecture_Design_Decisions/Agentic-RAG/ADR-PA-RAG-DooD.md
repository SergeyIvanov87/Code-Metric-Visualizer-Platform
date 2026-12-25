# ADR — Package Persistent Agentic RAG with Docker-out-of-Docker

## Status and scope

Implemented on the PA_RAG branch. This record describes how PA_RAG is packaged, how it starts, and which deployment settings and storage it exposes. [PR #138](https://github.com/SergeyIvanov87/Code-Metric-Visualizer-Platform/pull/138)

## Context and decision

PA_RAG includes several services, such as a document index, a chat agent, and an HTTP gateway. An operator should be able to transfer the application as one package and start it on a machine that already runs Docker.

A Docker **image** contains the program and files needed to create a **container**, which is an instance Docker can start and stop. The **Docker daemon** runs on the host machine and creates those containers. A **Docker socket** is the local endpoint through which a client sends requests to that daemon.

The decision is to distribute a **controller image** that carries the service images and their startup instructions. The controller asks the host daemon to start the services on the same host. This arrangement is called **Docker-out-of-Docker**, or **DooD**.

## How the images are packaged

1. The launcher reads the resolved Compose settings, including any overrides, to find the controller's image tag and the chat backend. The default tag is `persistent-rag/controller:local`, and the default backend is `cpu`.
2. The launcher builds the images for document ingestion and retrieval, chat inference, document storage, Chroma, the file uploader, REST, the HTTP ambassador, and the gateway controller. It also pulls Envoy.
3. The launcher runs `docker save` to write the service images into `images.tar`. The controller's Dockerfile copies that file into the controller image, along with the Compose files for the services, the startup script, and a file recording the selected backend.

The resulting controller image is the application bundle. To deploy a prebuilt controller, supply Docker with that image and the outer Compose file that names its tag. The default deployment also pulls the separate Docker socket proxy image. Qwen and embedding model weights download separately on first use. [Build launcher](../../Dood/persistent_Agentic_RAG/launch.sh) · [Controller Dockerfile](../../Dood/persistent_Agentic_RAG/Dockerfile)

## How the controller starts the services

The **outer Compose file** starts the controller and sets up its connection to Docker. The **internal Compose files**, which travel inside the controller image, describe the application services, their networks, and their storage.

```mermaid
flowchart LR
    Controller["Controller container"]
    Proxy["Socket proxy container"]
    Socket["Host Docker socket"]
    Daemon["Host Docker daemon"]
    Services["Application containers"]
    Controller -->|Default mode| Proxy
    Proxy --> Socket
    Controller -->|Direct mode| Socket
    Socket --> Daemon
    Daemon -->|Creates and starts| Services
```

- **Default mode** uses `launch.sh`. Compose mounts the host socket in the proxy and waits for the proxy to reach Docker. The controller sends requests to the proxy at `tcp://socket-proxy:2375` on a private network. The proxy forwards the enabled Docker API operations through the host socket.
- **Direct mode** uses `launch-direct.sh`. The Compose override mounts the host socket in the controller itself. The controller sends its requests through `unix:///var/run/docker.sock` inside the container.

Once it reaches the daemon, the controller runs `docker load` to import the bundled service images. It then applies the internal Compose configuration. The host daemon creates and starts each service in its own container alongside the controller. The controller reports ready after Compose finishes its startup checks and periodically asks Compose to bring the stack back to the specified state. On shutdown it asks Compose to remove the application containers and their network. Docker keeps the named volumes. [Outer Compose file](../../Dood/persistent_Agentic_RAG/compose.yaml) · [Direct-mode override](../../Dood/persistent_Agentic_RAG/compose.direct.yaml) · [Controller startup script](../../Dood/persistent_Agentic_RAG/entrypoint.sh)

## Default mode versus direct mode

Both modes run the same controller image and application services. They use the same application ports and named volumes. The choice determines how the controller reaches Docker and which Docker commands it can send.

| Aspect | Default mode with the socket proxy | Direct mode |
| --- | --- | --- |
| Docker access | Only the proxy mounts the host socket. The controller reaches the proxy over a private network. | The host socket is mounted in the controller itself. |
| Permissions | The proxy forwards the operations PA_RAG needs, such as loading images and creating containers, networks, and volumes. It blocks other operations, such as building images or executing commands in running containers. | The controller can use the full Docker API available through the selected daemon. This requires trusting it with access to the daemon's other containers, images, networks, and volumes. |
| Startup | Compose starts an extra container, pulls the proxy image if needed, and waits for the proxy to reach Docker. This adds a dependency to startup. | Compose starts the controller with the socket already mounted. Startup has fewer components and still depends on a valid socket path and working permissions. |
| Troubleshooting | Check the proxy health and logs as well as the host socket path and permissions. A 503 from the proxy can point to a missing, incorrect, or inaccessible socket. | Check the controller logs, the host socket path, and the controller's permission to connect to it. |

Use the default mode for ordinary deployments where the controller should have a narrower set of Docker operations. Direct mode is useful on a trusted local or development host when you want fewer components or need to isolate a proxy problem. The proxy still allows powerful operations such as creating containers, so both modes require trust in the controller image. In either mode, a read-only mount of the socket file still allows Docker commands to pass through it.

## Settings exposed to users

Environment variables are values the operator can supply when running the launcher. Defaults apply when the value is omitted.

| Setting | Default | What it controls |
| --- | --- | --- |
| `DOCKER_SOCKET_PATH` | `/var/run/docker.sock` | Absolute path to the host Docker socket. For a rootless socket such as `unix:///run/user/1000/docker.sock`, pass the filesystem path `/run/user/1000/docker.sock`. Applies to both launch modes. |
| `FS_API_VOLUME` | `persistent-rag-api` | Name of the Docker volume shared by services that communicate through the filesystem API. Use the same name to reuse it across launches. |
| `LLM_BACKEND` | `cpu` | Backend built into the chat image and recorded in the controller. Supported values are `cpu`, `nvidia`, and `intel`. Select the backend when building the controller. |
| `INTEL_RENDER_DEVICE` | `/dev/dri/renderD128` | Host GPU device exposed to `ai_chat_agent` when using the Intel backend. |
| `INTEL_RENDER_GID` | Required for Intel | Numeric group ID that grants the chat container access to the Intel render device. |
| `COMPOSE_FILE` | Bundled `compose.yaml` | Lets an operator supply Compose files in order, for example to override the controller tag or backend. The direct launcher adds its socket override last. |
| `PROXY_CA_FILE` | Unset | Optional path to a certificate used as a build secret by service Dockerfiles that support it. |

Clients can reach Envoy on host port `8080` and the REST API on host port `5000`. Consult the package README for launch commands and hardware requirements. [PA_RAG README](../../Dood/persistent_Agentic_RAG/README.md)

## Volumes and data ownership

A **named volume** is storage managed by Docker. Containers can mount the same named volume at an agreed path to share information. The controller's Compose project is named `persistent-rag`. Compose gives the managed volumes below a `persistent-rag_` prefix. The user selects the filesystem API volume's actual name using `FS_API_VOLUME`.

| Volume | Mounted at | What it holds |
| --- | --- | --- |
| Filesystem API volume | `/api` in API consumers | The shared API directory. Services exchange requests and responses through named pipes, which are filesystem entries that pass data between processes. An external API consumer can mount this same volume at `/api`. |
| `rag-db` | `/mnt` in Chroma | Chroma's vector index lives at `/mnt/chroma`. |
| `documents` | `/mnt/file_storage` in the document dispatcher | Stored documents. Preserve this volume with the [dispatcher’s private storage](../../ai_agents_framework/docs_dispatcher/sources/backend/dispatcher/README.md#compose-integration). |
| `models` | `/assets/models` in `ai_chat_agent` | Downloaded chat model files. |
| `agent-rag` | `/assets/rag` in `ai_agent` | The RAG service's dedicated assets directory. |
| `file-uploads` | `/uploads` in the file uploader | The uploader's shared storage with the initialization service, which sets its permissions. |
| `http-api-gateway-config` | `/var/lib/http-api-gateway` in the gateway controller and Envoy | Generated routing configuration. The gateway controller writes it and Envoy reads it. |

The Docker socket is a separate host bind mount that gives the proxy or controller access to an existing endpoint. Each agent also has a temporary, executable mount at `/mnt` for generated API scripts. Those scripts are created again when the service starts. [Internal Compose stack](../../Dood/persistent_Agentic_RAG/stack.yaml)

## Consequences

- A deployment can transfer and start the application bundle without a source checkout. Updating a bundled service requires rebuilding the controller.
- The fixed application project name and published ports support one PA_RAG deployment per Docker daemon. Restarting the stack preserves the named volumes so the new containers can reuse the existing data.
