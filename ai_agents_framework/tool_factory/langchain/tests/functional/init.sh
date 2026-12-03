#!/bin/bash
set -u

export WORK_DIR=${1:?test root is required}
export SHARED_API_DIR=${2:?shared API directory is required}
export API_SCHEMA_DIR=${3:?API schema directory is required}
export MAIN_SERVICE_NAME=api.pmccabe_collector.restapi.org
export PACKAGE_ROOT=${PACKAGE_ROOT:-/opt}
export PYTHONPATH="${WORK_DIR}:${WORK_DIR}/utils:${WORK_DIR}/utils/modules:${PACKAGE_ROOT}"

RET=0
for test_file in "${WORK_DIR}"/test_*.py; do
    if [ -z "${PYTEST_FILTER:-}" ]; then
        python -m pytest -x -r A -s --verbose "${test_file}"
    else
        python -m pytest -x -r A -s --verbose -k "${PYTEST_FILTER}" "${test_file}"
    fi
    VALUE=$?
    if [ "${VALUE}" -ne 0 ]; then
        RET=${VALUE}
    fi
    echo "Filesystem API snapshot after test execution: ${test_file}, result: ${VALUE}"
    ls -laR "${SHARED_API_DIR}"
done

echo "Final test result: ${RET}"
if [ "${EXIT_ONCE_DONE:-true}" = true ]; then
    exit "${RET}"
fi

sleep infinity &
wait $!
exit "${RET}"
