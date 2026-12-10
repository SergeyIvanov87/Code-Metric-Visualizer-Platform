#!/bin/sh
set -eu
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT=$(CDPATH= cd -- "$HERE/../.." && pwd)

compose() {
    if [ -z "${COMPOSE_FILE:-}" ]; then
        set -- -f "$HERE/compose.yaml" "$@"
    fi
    docker compose "$@"
}

read_controller_settings() {
    config=$(compose config --format json rag)
    settings=$(printf '%s\n' "$config" | python3 -c '
import json
import sys

controller = json.load(sys.stdin)["services"]["rag"]
backend = controller["build"]["args"]["LLM_BACKEND"]
if backend not in ("cpu", "nvidia", "intel"):
    sys.exit(f"Unsupported LLM_BACKEND: {backend}. Expected cpu, nvidia, or intel.")
print(backend, controller["image"])
')
    read -r backend controller_image <<EOF
$settings
EOF
}

build_image() {
    if [ -n "${PROXY_CA_FILE:-}" ]; then
        set -- --secret "id=proxy_ca,src=$PROXY_CA_FILE" "$@"
    fi
    docker build "$@"
}

build() (
    # The archive and its backend marker are shared by builds from this folder.
    flock 9
    [ -d "$ROOT/ai_agents_framework" ] || {
        echo 'Build requires this folder at Dood/persistent_Agentic_RAG in the source repository.' >&2
        exit 1
    }
    trap 'rm -f "$HERE/images.tar.tmp" "$HERE/llm-backend.tmp"' EXIT

    build_image -t persistent-rag/agent:local -f "$ROOT/ai_agents_framework/ai_agent/Dockerfile" "$ROOT"
    set -- --build-arg "LLM_BACKEND=$backend"
    if [ "$backend" = nvidia ]; then
        set -- "$@" --build-arg BASE_IMAGE=nvidia/cuda:12.6.3-devel-ubuntu24.04
    fi
    build_image "$@" -t "persistent-rag/chat-agent:$backend" -f "$ROOT/ai_agents_framework/ai_chat_agent/Dockerfile" "$ROOT"
    # WORKDIR already creates /package in the upstream dispatcher Dockerfile.
    mkdir -p "$ROOT/work/persistent-rag"
    sed 's/mkdir \/package$/mkdir -p \/package/' "$ROOT/ai_agents_framework/docs_dispatcher/Dockerfile" > "$ROOT/work/persistent-rag/dispatcher.Dockerfile"
    # Preserve the upstream allowlist for the generated dispatcher Dockerfile.
    cp "$ROOT/ai_agents_framework/docs_dispatcher/Dockerfile.dockerignore" "$ROOT/work/persistent-rag/dispatcher.Dockerfile.dockerignore"
    build_image -t persistent-rag/dispatcher:local -f "$ROOT/work/persistent-rag/dispatcher.Dockerfile" "$ROOT"
    build_image -t persistent-rag/rag-base:local -f "$ROOT/ai_agents_framework/RAG/Dockerfile" "$ROOT"
    build_image -t persistent-rag/rag:local -f "$HERE/RAG.Dockerfile" "$HERE"
    build_image --build-context common="$ROOT/common" -t persistent-rag/file-uploader:local -f "$ROOT/utility/file-uploader/Dockerfile" "$ROOT/utility/file-uploader"
    build_image --build-context common="$ROOT/common" -t persistent-rag/rest-api:local -f "$ROOT/rest_api/Dockerfile.isolated" "$ROOT/rest_api"
    build_image -t persistent-rag/ai-agent-http-ambassador:local -f "$ROOT/ai_agents_framework/ai_agent_http_ambassador/Dockerfile" "$ROOT"
    build_image -t persistent-rag/http-api-gateway-controller:local -f "$ROOT/fs_api_proxy/http_api_gateway/Dockerfile.controller" "$ROOT"
    docker pull envoyproxy/envoy:v1.36.0
    docker save -o "$HERE/images.tar.tmp" persistent-rag/agent:local "persistent-rag/chat-agent:$backend" \
        persistent-rag/dispatcher:local persistent-rag/rag:local \
        persistent-rag/file-uploader:local persistent-rag/rest-api:local \
        persistent-rag/ai-agent-http-ambassador:local persistent-rag/http-api-gateway-controller:local \
        envoyproxy/envoy:v1.36.0
    printf '%s\n' "$backend" > "$HERE/llm-backend.tmp"
    mv "$HERE/images.tar.tmp" "$HERE/images.tar"
    mv "$HERE/llm-backend.tmp" "$HERE/llm-backend"
    compose build rag
) 9< "$HERE"

case "${1:-up}" in
    build) read_controller_settings; build ;;
    up)
        read_controller_settings
        if [ "$(docker image inspect --format '{{index .Config.Labels "llm-backend"}}' "$controller_image" 2>/dev/null)" != "$backend" ]; then
            build
        fi
        compose up -d --no-build
        ;;
    down) compose stop rag; compose down ;;
    logs) compose logs -f rag ;;
    *) echo "Usage: $0 [build|up|down|logs]" >&2; exit 2 ;;
esac
