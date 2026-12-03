FROM python:3.12-slim

WORKDIR /tests

ARG PYTEST_FILTER=
ENV PYTEST_FILTER=${PYTEST_FILTER}
ARG EXIT_ONCE_DONE=true
ENV EXIT_ONCE_DONE=${EXIT_ONCE_DONE}
ENV PYTHONPATH=/tests:/tests/utils:/tests/utils/modules:/opt

RUN apt-get update \
    && apt-get install -y --no-install-recommends bash coreutils hostname inotify-tools \
    && rm -rf /var/lib/apt/lists/*
RUN python -m pip install --no-cache-dir pytest langchain jsonschema

COPY common/modules /tests/utils/modules
COPY common/shell_utils/fifo_logger.sh /tests/utils/shell_utils/fifo_logger.sh
COPY common/build_api_executors.py /tests/utils/build_api_executors.py
COPY common/build_api_pseudo_fs.py /tests/utils/build_api_pseudo_fs.py
COPY common/build_api_services.py /tests/utils/build_api_services.py
COPY common/tests/console_server.py /tests/console_server.py
COPY common/tests/services_utils.py /tests/services_utils.py
COPY common/tests/settings.py /tests/settings.py
COPY common/tests/utils.py /tests/utils.py
COPY ai_agents_framework/tool_factory/__init__.py /opt/tool_factory/__init__.py
COPY ai_agents_framework/tool_factory/common /opt/tool_factory/common
COPY ai_agents_framework/tool_factory/langchain /opt/tool_factory/langchain
COPY ai_agents_framework/tool_factory/langchain/tests/functional/API /API
COPY ai_agents_framework/tool_factory/langchain/tests/functional/api_generator.py /tests/api_generator.py
COPY ai_agents_framework/tool_factory/langchain/tests/functional/conftest.py /tests/conftest.py
COPY ai_agents_framework/tool_factory/langchain/tests/functional/test_*.py /tests/
COPY --chmod=0755 ai_agents_framework/tool_factory/langchain/tests/functional/init.sh /init.sh

ENTRYPOINT ["/init.sh", "/tests", "/api", "/API"]
