FROM test_pseudo_fs

ARG ENABLE_FIFO_LOGGER=false
ENV ENABLE_FIFO_LOGGER=${ENABLE_FIFO_LOGGER}

ARG UID=1531
ARG GID=23456
ARG USER=ai_agent_rag_functional_tester
ENV UID=$UID GID=$GID USER=$USER GROUPNAME=pmccabe

# The tester deliberately receives only the public API descriptions and test
# fixtures. No private implementation file is part of this image.
COPY ai_agents_framework/ai_agent/API /API
COPY ai_agents_framework/ai_agent/test/*.py /tests/
COPY ai_agents_framework/ai_agent/test/init.sh /tests/init.sh

RUN dos2unix /tests/init.sh /tests/*.py \
 && chmod +x /tests/init.sh \
 && PYTHONPATH=/tests/utils:/tests/utils/modules python /tests/utils/canonize_internal_api.py /API/deps api.pmccabe_collector.restapi.org/ai_agent \
 && addgroup --gid "$GID" "$GROUPNAME" \
 && adduser --disabled-password --gecos "" --home /tests --uid "$UID" \
      --ingroup "$GROUPNAME" --no-create-home "$USER" \
 && chown -R "$USER:$GROUPNAME" /tests /API

USER $USER
ENTRYPOINT ["/tests/init.sh"]
