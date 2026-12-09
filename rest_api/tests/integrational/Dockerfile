# syntax=docker/dockerfile:1

FROM test_pseudo_fs

ARG ENABLE_FIFO_LOGGER=false
ENV ENABLE_FIFO_LOGGER=${ENABLE_FIFO_LOGGER}

# install app dependencies
RUN --mount=type=secret,id=proxy_ca,mode=0444 \
    /usr/local/bin/with-proxy-ca.sh apk add --no-cache py3-requests curl

COPY rest_api/API /API

COPY rest_api/*.py /tests/
COPY rest_api/tests/*.py /tests/
COPY rest_api/tests/integrational/*.sh /tests/
COPY rest_api/tests/integrational/*.py /tests/

# copy API schemas
COPY cyclomatic_complexity/API/*.json /tests/collected_API/
COPY rrd_analytic/API/*.json /tests/collected_API/

RUN dos2unix /tests/*

VOLUME ["/api"]

ENTRYPOINT ["/tests/init.sh", "/tests", "/api"]
