#!/bin/sh
set -eu
# Find the launcher directory and repository root, even when called from elsewhere.
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT=$(CDPATH= cd -- "$HERE/../.." && pwd)

# Use the bundled Compose file unless the caller supplies files via COMPOSE_FILE.
# "$@" passes every argument through as a separate word.
compose() {
    if [ -z "${COMPOSE_FILE:-}" ]; then
        set -- -f "$HERE/compose.yaml" "$@"
    fi
    docker compose "$@"
}

# Ask Compose to merge overrides and expand variables first. Its rendered YAML
# uses consistent indentation, so sed can isolate the rag service and its build
# arguments before grep looks for the two settings the launcher needs.
read_controller_settings() {
    config=$(compose config rag)
    controller=$(printf '%s\n' "$config" |
        sed -n '/^services:$/,/^[^ ]/p' |
        sed -n '/^  rag:$/,/^  [^ ]/p')
    build_args=$(printf '%s\n' "$controller" |
        sed -n '/^    build:$/,/^    [^ ]/p' |
        sed -n '/^      args:$/,/^      [^ ]/p')
    backend_line=$(printf '%s\n' "$build_args" | grep '^        LLM_BACKEND: ' || true)
    image_line=$(printf '%s\n' "$controller" | grep '^    image: ' || true)

    # "#*: " removes the YAML key and the space after the colon.
    backend=${backend_line#*: }
    controller_image=${image_line#*: }
    # Compose quotes image names that YAML could mistake for numbers or booleans.
    controller_image=${controller_image#\"}
    controller_image=${controller_image%\"}
    case "$backend" in
        cpu|nvidia|intel) ;;
        *) echo "Unsupported LLM_BACKEND: ${backend:-missing}. Expected cpu, nvidia, or intel." >&2; exit 2 ;;
    esac
    if [ -z "$controller_image" ]; then
        echo 'Set an image name for the rag service in Compose.' >&2
        exit 2
    fi
}

# Run docker build with the caller's arguments. If supplied, mount the proxy CA
# as a BuildKit secret so Dockerfiles can use it without storing it in an image.
build_image() {
    if [ -n "${PROXY_CA_FILE:-}" ]; then
        set -- --secret "id=proxy_ca,src=$PROXY_CA_FILE" "$@"
    fi
    docker build "$@"
}

# Build the sibling images, save them in an archive, and bake the archive and
# the selected backend into the controller. Parentheses give this function its
# own shell so its cleanup trap and temporary arguments stay local to the build.
build() (
    # File descriptor 9 opens this directory below. flock waits for any other
    # launcher building here to finish before we write the shared archive and
    # backend marker. The lock is released when this build shell exits.
    flock 9
    [ -d "$ROOT/ai_agents_framework" ] || {
        echo 'Build requires this folder at Dood/persistent_Agentic_RAG in the source repository.' >&2
        exit 1
    }
    trap 'rm -f "$HERE/images.tar.tmp" "$HERE/llm-backend.tmp" "$HERE/stack.bundle.yaml.tmp"' EXIT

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
    # Resolve dispatcher includes while the source tree is available. The
    # controller still selects its API volume and inference backend at runtime.
    docker compose -f "$HERE/stack.yaml" config --no-interpolate --no-normalize --no-path-resolution > "$HERE/stack.bundle.yaml.tmp"
    images=$(LLM_BACKEND="$backend" docker compose -f "$HERE/stack.bundle.yaml.tmp" config --images)
    set --
    for image in $(printf '%s\n' "$images" | sort -u); do
        case "$image" in
            persistent-rag/*) ;;
            *) docker pull "$image" ;;
        esac
        set -- "$@" "$image"
    done
    docker save -o "$HERE/images.tar.tmp" "$@"
    printf '%s\n' "$backend" > "$HERE/llm-backend.tmp"
    mv "$HERE/stack.bundle.yaml.tmp" "$HERE/stack.bundle.yaml"
    mv "$HERE/images.tar.tmp" "$HERE/images.tar"
    mv "$HERE/llm-backend.tmp" "$HERE/llm-backend"
    compose build rag
) 9< "$HERE"

# The first argument selects a command and defaults to up. On up, check the
# image label so a backend change triggers a rebuild before Compose starts it.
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
