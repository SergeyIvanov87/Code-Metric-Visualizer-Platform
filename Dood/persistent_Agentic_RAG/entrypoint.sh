#!/bin/sh
set -eu
export DOCKER_CONFIG=/tmp/docker
mkdir -p "$DOCKER_CONFIG"
STACK_DIR=/opt/persistent-rag
LLM_BACKEND=$(cat "$STACK_DIR/llm-backend")
export LLM_BACKEND

# Only this endpoint is available to the controller; no raw socket is mounted.
compose() {
    case "$LLM_BACKEND" in
        nvidia|intel) set -- -f "$STACK_DIR/stack.$LLM_BACKEND.yaml" "$@" ;;
    esac
    docker compose -f "$STACK_DIR/stack.yaml" "$@"
}
cleanup() {
    rm -f /tmp/ready
    trap - TERM INT EXIT
    compose down --timeout 30 || true
}
trap 'exit 0' TERM INT
trap cleanup EXIT
attempt=0
until daemon_status=$(docker version --format '{{.Server.Version}}' 2>&1); do
    attempt=$((attempt + 1))
    if [ "$attempt" -ge 60 ]; then
        printf '%s\n' "Cannot reach the Docker daemon through $DOCKER_HOST." "$daemon_status" >&2
        exit 1
    fi
    sleep 1 & wait $!
done
docker load -i "$STACK_DIR/images.tar"
compose up -d --wait --wait-timeout 600 &
wait $!
touch /tmp/ready
echo "Persistent Agentic RAG is ready (LLM_BACKEND=$LLM_BACKEND, FS_API_VOLUME=$FS_API_VOLUME)"
while :; do
    sleep 15 & wait $!
    # Reconcile missing/stopped siblings after host-daemon restarts.
    compose up -d --wait --wait-timeout 600 &
    wait $!
done
