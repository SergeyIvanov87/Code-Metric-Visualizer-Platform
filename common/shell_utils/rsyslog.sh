#!/bin/bash

# Set the caller's PID variable to empty on failure. Start in the caller's
# shell so it owns the background process and can wait for it on shutdown.
launch_instance() {
    local -n instance_pid=$1
    local LOGGER_FILE_PATH=$2 RSYSLOG_CONFIG=$3
    local rsyslog_path rsyslog_template pid attempt
    instance_pid=
    mkdir -p -- "${LOGGER_FILE_PATH%/*}" || return 0
    ( umask 0027; : >> "${LOGGER_FILE_PATH}" ) || return 0
    rsyslog_path=${LOGGER_FILE_PATH//\\/\\\\}
    rsyslog_path=${rsyslog_path//\"/\\\"}
    rsyslog_template=$(< /etc/rsyslog-fifo.conf) || return 0
    printf '%s\n' "${rsyslog_template//\$\{LOGGER_FILE_PATH\}/"$rsyslog_path"}" > "${RSYSLOG_CONFIG}" || return 0

    doas -u root rsyslogd -n -iNONE -f "${RSYSLOG_CONFIG}" &
    pid=$!
    for (( attempt=0; attempt<100; attempt++ )); do
        if [[ -S /dev/log ]] && doas -u root kill -0 "${pid}" 2>/dev/null; then
            instance_pid=${pid}
            return 0
        fi
        sleep 0.05
    done

    echo "rsyslog did not start or create /dev/log" >&2
    if doas -u root kill -TERM "${pid}" 2>/dev/null; then
        wait "${pid}" || true
    fi
    return 0
}
