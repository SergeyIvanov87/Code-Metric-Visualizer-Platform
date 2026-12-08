#!/bin/bash

INIT_TIMESTAMP=$(date -u +%Y%m%dT%H%M%S%NZ)

export WORK_DIR=${1}
export INITIAL_PROJECT_LOCATION=${2}
export OPT_DIR=${3}
export SHARED_API_DIR=${4}
export PYTHONPATH="${3}:${3}/modules"

export MAIN_SERVICE_NAME=api.pmccabe_collector.restapi.org
export MICROSERVICE_NAME=${MICROSERVICE_NAME:-cyclomatic_complexity}
export SERVICE_SHARED_API_PATH="${SHARED_API_DIR}/${MAIN_SERVICE_NAME}/cyclomatic_complexity"

export INNER_API_SCHEMA_DIR=${WORK_DIR}/API

README_FILE_PATH=${SHARED_API_DIR}/${MAIN_SERVICE_NAME}/cyclomatic_complexity/README-API-STATISTIC.md

# use source this script as fast way to setup environment for debugging
echo "export WORK_DIR=${WORK_DIR}
export INITIAL_PROJECT_LOCATION=${INITIAL_PROJECT_LOCATION}
export OPT_DIR=${OPT_DIR}
export SHARED_API_DIR=${SHARED_API_DIR}
export MAIN_SERVICE_NAME=${MAIN_SERVICE_NAME}
export INNER_API_SCHEMA_DIR=${INNER_API_SCHEMA_DIR}
export PYTHONPATH=${PYTHONPATH}
export MICROSERVICE_NAME=${MICROSERVICE_NAME@Q}
export SERVICE_SHARED_API_PATH=${SERVICE_SHARED_API_PATH@Q}" > "${WORK_DIR}/env.sh"

source ${OPT_DIR}/shell_utils/init_utils.sh

echo "Premature cleanup..."
rm -f ${README_FILE_PATH}
doas -u root env PYTHONPATH=${PYTHONPATH} SHARED_API_DIR=${SHARED_API_DIR} MAIN_SERVICE_NAME=${MAIN_SERVICE_NAME} ${OPT_DIR}/api_management.py "${INNER_API_SCHEMA_DIR}" ${MAIN_SERVICE_NAME} ${SHARED_API_DIR} &
doas -u root kill -15 $!


# I use standalone python-based process here to listen to SIGNAL and make PIPEs clearance.
# For any reason, if I just esecute new python process in a trap handler then it will hangs for a long time until executed.
# The default timeour for graceful termination in docker compose exceeds this interval and the container would be killed ungracefully,
# which means no guarantee in PIPEs clearance and hang out processes unblocking
#
# So, to speed up this termination time until being ungracefully killed,
# I just launch this signal listener in background and then resend any signal being catched in the `trap`-handler
# It works as expected
${OPT_DIR}/api_management.py ${INNER_API_SCHEMA_DIR} ${MAIN_SERVICE_NAME} ${SHARED_API_DIR} &
API_MANAGEMENT_PID=$!

declare -A SERVICE_WATCH_PIDS
RSYSLOG_PID=
termination_handler(){
    local status=$1
    trap - EXIT
    rm -f ${README_FILE_PATH}
    gracefull_shutdown SERVICE_WATCH_PIDS ${API_MANAGEMENT_PID}
    if [[ -n ${RSYSLOG_PID} ]]; then
        doas -u root kill -TERM "${RSYSLOG_PID}" 2>/dev/null || true
        wait "${RSYSLOG_PID}" || true
    fi
    exit "${status}"
}
trap 'termination_handler 0' SIGHUP SIGQUIT SIGABRT SIGALRM SIGTERM
trap 'termination_handler "$?"' EXIT

# TODO consider use launch_inner_api_services!
${OPT_DIR}/build_api_executors.py ${INNER_API_SCHEMA_DIR} ${WORK_DIR} -o ${WORK_DIR}
${OPT_DIR}/build_api_services.py ${INNER_API_SCHEMA_DIR} ${WORK_DIR} -o ${WORK_DIR}/services
doas -u root env PYTHONPATH=${PYTHONPATH} SHARED_API_DIR=${SHARED_API_DIR} MAIN_SERVICE_NAME=${MAIN_SERVICE_NAME} ${OPT_DIR}/build_api_pseudo_fs.py ${INNER_API_SCHEMA_DIR} ${SHARED_API_DIR}
doas -u root chown -R $USER:$GROUPNAME "${SHARED_API_DIR}/${MAIN_SERVICE_NAME}/cyclomatic_complexity"

LOGGER_FILE_PATH="${SERVICE_SHARED_API_PATH}/logs/fifo_${INIT_TIMESTAMP}.log"
mkdir -p -- "${LOGGER_FILE_PATH%/*}" || exit 1
( umask 0027; : >> "${LOGGER_FILE_PATH}" ) || exit 1
RSYSLOG_CONFIG="${WORK_DIR}/rsyslog-fifo.conf"
rsyslog_path=${LOGGER_FILE_PATH//\\/\\\\}
rsyslog_path=${rsyslog_path//\"/\\\"}
rsyslog_template=$(< /etc/rsyslog-fifo.conf) || exit 1
printf '%s\n' "${rsyslog_template//\$\{LOGGER_FILE_PATH\}/"$rsyslog_path"}" > "${RSYSLOG_CONFIG}" || exit 1
doas -u root rsyslogd -n -iNONE -f "${RSYSLOG_CONFIG}" &
RSYSLOG_PID=$!
for (( attempt=0; attempt<100; attempt++ )); do
    [[ -S /dev/log ]] && break
    sleep 0.05
done
if [[ ! -S /dev/log ]]; then
    echo "rsyslog did not create /dev/log" >&2
    exit 1
fi

#${OPT_DIR}/make_api_readme.py ${INNER_API_SCHEMA_DIR} > ${README_FILE_PATH}
#chmod g+rw ${README_FILE_PATH}
#${OPT_DIR}/make_api_readme.py ${INNER_API_SCHEMA_DIR}  | ( umask 0033; cat >> ${README_FILE_PATH} )
# TODO think about necessity in creating any pivot metrics
# There are few disadvantages about it:
# 1) for a large project it will introduce latency in container starting, because
# a lot of files requires more time to build statistic
# 2) It's not possible to pass an universal argument to configure source files lists
# for colelcting statistics and to specify any other precision parameters
# 3) taking into account the previous points the collected statistics might not apt
# for durther holistic analysis
#
# Conclusion: do not attempt to call any API commands to build statistic here in init.sh

launch_fs_api_services SERVICE_WATCH_PIDS "${WORK_DIR}/services/"

echo -e "${BBlue}Populating README file...${Color_Off}"
${OPT_DIR}/make_api_readme.py ${INNER_API_SCHEMA_DIR}  | ( umask 0033; cat >> ${README_FILE_PATH} )

echo -e "${BGreen}The service is ready${Color_Off}"
sleep infinity &
wait $!
