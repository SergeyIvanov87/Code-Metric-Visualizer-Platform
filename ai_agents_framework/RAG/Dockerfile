FROM chromadb/chroma:1.5.9.dev10-amd64

ARG ENABLE_FIFO_LOGGER=false
ENV ENABLE_FIFO_LOGGER=${ENABLE_FIFO_LOGGER}

ADD ai_agents_framework/RAG/bootstrap.sh /etc/bootstrap.sh
RUN apt-get update && apt-get install -y openssh-server curl

ENTRYPOINT ["/bin/bash","-c"]
CMD ["/etc/bootstrap.sh"]
