# syntax=docker/dockerfile:1

FROM alpine:3.20.6

ARG ENABLE_FIFO_LOGGER=false
ENV ENABLE_FIFO_LOGGER=${ENABLE_FIFO_LOGGER}

WORKDIR tests

# install app dependencies
COPY --chmod=0755 common/proxy_setup_image_helpers/with-proxy-ca.sh /usr/local/bin/with-proxy-ca.sh
RUN --mount=type=secret,id=proxy_ca,mode=0444 \
    /usr/local/bin/with-proxy-ca.sh apk add --no-cache coreutils python3 pytest dos2unix inotify-tools bash

COPY common/tests/*.py /tests/

# TODO temporary source of utils
RUN mkdir -p /tests/utils
COPY common/*.py /tests/utils/
COPY common/modules /tests/utils/modules
COPY common/shell_utils /tests/utils/shell_utils

RUN dos2unix /tests/*
RUN dos2unix /tests/utils/*
RUN dos2unix /tests/utils/modules/*
RUN dos2unix /tests/utils/shell_utils/*

ARG EXIT_ONCE_DONE=true
ENV EXIT_ONCE_DONE=$EXIT_ONCE_DONE

COPY common/images/test_pseudo_fs/init.sh /init.sh
RUN dos2unix /init.sh

VOLUME ["/api", "/mnt"]

ENTRYPOINT ["/init.sh"]
