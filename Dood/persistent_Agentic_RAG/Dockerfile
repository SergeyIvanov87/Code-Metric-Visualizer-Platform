FROM docker:28.4.0-cli
ARG LLM_BACKEND=cpu
LABEL llm-backend="${LLM_BACKEND}"
WORKDIR /opt/persistent-rag
COPY llm-backend ./
RUN case "$LLM_BACKEND" in cpu|nvidia|intel) ;; *) exit 2 ;; esac \
 && [ "$(cat llm-backend)" = "$LLM_BACKEND" ] \
 || { echo "Rebuild the image bundle for LLM_BACKEND=$LLM_BACKEND with launch.sh build" >&2; exit 1; }
COPY stack.bundle.yaml ./stack.yaml
COPY images.tar stack.nvidia.yaml stack.intel.yaml entrypoint.sh ./
ENTRYPOINT ["/bin/sh", "/opt/persistent-rag/entrypoint.sh"]
