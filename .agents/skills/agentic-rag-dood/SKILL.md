---
name: agentic-rag-dood
description: Use when building, updating, or troubleshooting the PA_RAG Docker-out-of-Docker package in Dood/persistent_Agentic_RAG.
---

# Build and verify PA_RAG DooD

Apply the [generic image packaging skill](../dood-image-packaging/SKILL.md) first. Use the [PA_RAG ADR](../../../Architecture_Design_Decisions/Agentic-RAG/ADR-PA-RAG-DooD.md) for the architecture and the [package README](../../../Dood/persistent_Agentic_RAG/README.md) for commands and settings.

1. **Build from the repository root.** Run `./Dood/persistent_Agentic_RAG/launch.sh build` when bundled code or `stack.yaml` changes. The controller builds with `LLM_BACKEND=cpu` by default. Select `nvidia` or `intel` for `ai_chat_agent` using the existing backend profiles, and check the matching host device requirements.
2. **Start in the desired mode.** Use `launch.sh up` for the socket proxy or `launch-direct.sh up` for direct access. Set `DOCKER_SOCKET_PATH` to the host's socket path, such as `/run/user/1000/docker.sock`. Reuse `FS_API_VOLUME` across launches to share the same `/api` volume.
3. **Preserve the service split.** `ai_agent` handles ingestion and retrieval through Chroma. `ai_chat_agent` loads the LLM and retrieves through the shared filesystem API. Both agents directly execute scripts under `/mnt/generated`, so their temporary `/mnt` mounts need `exec`. Keep obsolete vector database arguments out of the generated chat command. An empty port fails argument parsing before model loading.
4. **Check a real request.** Use the [DooD workflow](../../../.github/workflows/dood_ai_persistent_agentic_rag.yml) for packaged startup and HTTP route checks, and the existing component suites for isolated coverage. To verify the deployed path, submit an upload and a chat `POST` through Envoy on `8080`. Confirm a response from the packaged agents. The chat test in the ambassador suite uses a stub model, so report real model inference separately.
