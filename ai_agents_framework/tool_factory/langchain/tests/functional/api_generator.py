"""Generate filesystem API executors that delegate to a per-test stub."""

import api_fs_exec_utils


def generate_request_exec_script(name, script, desired_file_ext):
    del name
    result_extension = f".{desired_file_ext}" if desired_file_ext else ""
    body = (
        *api_fs_exec_utils.generate_exec_header(),
        "",
        *api_fs_exec_utils.generate_get_result_type(result_extension),
        "",
        *api_fs_exec_utils.generate_api_node_env_init(),
        "",
        *api_fs_exec_utils.generate_read_api_fs_args(
            preserve_empty_named_values=True
        ),
        "",
        r'"$(dirname "$0")/req_cmd.sh" "${OVERRIDEN_CMD_ARGS[@]}"',
    )
    script.writelines(f"{line}\n" for line in body)


def get():
    return {}, {}
