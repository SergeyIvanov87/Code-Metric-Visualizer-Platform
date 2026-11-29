import json
import re
import socket

from id_ranges import parse_id_ranges

from distutils.version import StrictVersion
from pathlib import Path, PurePosixPath
from urllib.parse import quote
from uuid import uuid4

from api_schema_utils import (
    gather_api_schemas_from_mount_point,
    compose_api_queries_pipe_names,
)
from api_fs_query import APIQueryInterruptible
from doc_type_association import document_type


LOGICAL_FILE_URI_METADATA_KEY = "logical_file_uri"


def get_doc_dispatcher_queries(
    api_mount_point: Path, domain_name_api_entry: str
) -> dict:
    gathered_fs_API, _ = gather_api_schemas_from_mount_point(
        api_mount_point, domain_name_api_entry
    )
    return gathered_fs_API


def get_normalized_api_queries(
    shared_api_dir, main_service_name, query_normalizarion_map: dict
):
    api_queries = get_doc_dispatcher_queries(shared_api_dir, main_service_name)

    # Check API consistency
    if len(api_queries) == 0:
        raise RuntimeError(
            f"Cannot detect API queries by path: {shared_api_dir} and service name: {main_service_name}"
        )

    normalized_api_queries = {}
    for non_normalized_query_name, api_query in api_queries.items():
        for query_name, query_re in query_normalizarion_map.items():
            # Discovery keys normalize path separators to underscores; also
            # match the schema path so endpoint expressions work with either.
            if query_re.match(non_normalized_query_name) or query_re.match(api_query["Query"]):
                normalized_api_queries[query_name] = (
                    get_last_query_version(
                        normalized_api_queries[query_name], api_query
                    )
                    if query_name in normalized_api_queries.keys()
                    else api_query
                )

    for normalized_query_name in query_normalizarion_map.keys():
        if normalized_query_name not in normalized_api_queries.keys():
            raise RuntimeError(
                f'Cannot find the query "{normalized_query_name}" among available API, available normailized queries: {normalized_api_queries.keys()}\n, non-normalized queries: \n{api_queries.keys()}'
            )
    return normalized_api_queries


def generate_inner_session_id(session_id_prefix, query_name="rag_add"):
    hostname = socket.gethostname()
    return f"{session_id_prefix}_{hostname}_{query_name}_{uuid4().hex}"


def create_api_query_interruptible(shared_api_dir, query_json_description, session_id):
    query_pipes = compose_api_queries_pipe_names(
        shared_api_dir, query_json_description, session_id
    )

    query = APIQueryInterruptible(query_pipes, remove_session_pipe_on_result_done=False)
    if not query.is_valid():
        raise RuntimeError(f"The API query: {query_json_description} isn't ready")
    return query


def _execute_json_query(query, session_id, timeout, exec_args, description):
    """Execute an interruptible filesystem API query and decode its JSON result."""
    status, timeout_elapsed = query.execute(timeout, exec_args)
    if not status:
        raise RuntimeError(
            f"Cannot execute {description}, status: {status}, "
            f"elapsed timeout: {timeout_elapsed}, session: {session_id}"
        )

    status, result, timeout_elapsed = query.wait_result(
        timeout_elapsed,
        session_id,
        0.1,
        max(1, timeout_elapsed / 0.1),
        False,
    )
    if not status:
        raise RuntimeError(
            f"Cannot execute {description}: waiting for result failed, "
            f"status: {status}, result: {result}, "
            f"elapsed timeout: {timeout_elapsed}, session: {session_id}"
        )
    try:
        return json.loads(result)
    except (TypeError, json.JSONDecodeError) as ex:
        raise RuntimeError(
            f"Cannot execute {description}: invalid JSON result for session "
            f"{session_id}: {result}"
        ) from ex


def start_uploader(query, request, config, session_id, timeout=10):
    """Start the streaming-directory uploader through a prepared API handle."""
    names = (
        "WaitInitialQueryTimeoutSec", "WaitQueryUpdateTimeoutSec",
        "WaitResultConsumptionTimeoutSec", "file_allow_regex",
        "file_skip_regex", "dir_allow_regex", "dir_skip_regex",
    )
    arguments = " ".join(
        [f"SESSION_ID={session_id}"]
        + [f"{name}={json.dumps(str(config[name]))}" for name in names]
    )
    report = _execute_json_query(
        query,
        session_id,
        timeout,
        arguments,
        "streaming_directory_events",
    )
    (request / "uploader.json").write_text(json.dumps(report))
    return report


def augmented_metadata(original, relative):
    """Append path metadata and its reserved logical URI key-value pair."""
    relative_path = PurePosixPath(relative).as_posix()
    tokens = ",".join(PurePosixPath(relative_path).parts)
    logical_file_uri = (
        f"{LOGICAL_FILE_URI_METADATA_KEY}="
        f"{quote(relative_path, safe='/')}"
    )
    return ",".join(
        value for value in ((original or "").strip(), tokens, logical_file_uri)
        if value
    )


def _metadata_for_chunk(metadata, chunk_num):
    if metadata is None:
        return str(chunk_num)

    marker = f",{LOGICAL_FILE_URI_METADATA_KEY}="
    marker_position = metadata.rfind(marker)
    if marker_position >= 0:
        return (
            f"{metadata[:marker_position]}_{chunk_num}"
            f"{metadata[marker_position:]}"
        )
    if metadata.startswith(f"{LOGICAL_FILE_URI_METADATA_KEY}="):
        return f"{chunk_num},{metadata}"
    return f"{metadata}_{chunk_num}"


def rag_add_file(query, session_id, config, stage, relative, sequence, timeout=300):
    """Add one staged file to RAG through a prepared API handle."""
    uri = stage / relative
    metadata = augmented_metadata(config["metadata"], relative)
    resolved_doc_type = document_type(relative)
    arguments = " ".join((
        f"SESSION_ID={session_id}",
        f"-URI={json.dumps(str(uri), ensure_ascii=False)}",
        f"-metadata={json.dumps(metadata, ensure_ascii=False)}",
        f"-doc_type={resolved_doc_type}",
        f"-preserveOriginal={config.get('preserveOriginal', '1')}",
    ))
    result = _execute_json_query(
        query,
        session_id,
        timeout,
        arguments,
        "rag_add",
    )
    succeeded = result.get("error_code") in (0, "0")
    return {
        "sequence": sequence,
        "status": "added" if succeeded else "failed",
        "path": relative,
        "doc_type": resolved_doc_type,
        "doc_id": result.get("doc_id", ""),
        "rag_result": result,
    }


def execute_put_doc_query(
    query: APIQueryInterruptible,
    session_id,
    timeout_elapsed,
    doc_uri,
    doc_type,
    doc_metadata,
    preserveOriginal=1,
):
    exec_args_array = [
        f"SESSION_ID={session_id}",
    ]
    if doc_type:
        exec_args_array.append(f"-doc_type={doc_type}")

    # The filesystem API tokenizer removes these transport quotes before
    # the dispatcher passes the complete path to argparse and storage.
    escaped_doc_uri = str(doc_uri).replace("\\", "\\\\").replace('"', '\\"')
    exec_args_array.append(f'-URI="{escaped_doc_uri}"')
    exec_args_array.append(f"-preserveOriginal={preserveOriginal}")

    if doc_metadata is not None:
        exec_args_array.append(f"-metadata={json.dumps(doc_metadata, ensure_ascii=False)}")

    exec_args = " ".join(exec_args_array)

    status, timeout_elapsed = query.execute(timeout_elapsed, exec_args)
    if not status:
        raise RuntimeError(
            f"Cannot put the entire doc by URI: {doc_uri} into the rag_doc_dispatcher, status: {status}, elapsed timeout: {timeout_elapsed}"
        )

    # TODO Reconsile timeout_elapsed and wait for pipe creation sleep duration and cycles
    status, result, timeout_elapsed = query.wait_result(
        timeout_elapsed, session_id, 0.1, timeout_elapsed / 0.1, False
    )
    if not status:
        raise RuntimeError(
            f"Cannot put the entire doc by URI: {doc_uri} into the rag_doc_dispatcher: waiting of result failed, status: {status}, result: {result}, elapsed timeout: {timeout_elapsed}"
        )

    put_doc_result = json.loads(result)
    if put_doc_result["error_code"] != 0:
        raise RuntimeError(
            f"Cannot put the entire doc by URI: {doc_uri} into the rag_doc_dispatcher, error: {put_doc_result['error_msg']}"
        )

    assert (
        "unique_id" in put_doc_result.keys()
    ), "put_doc must return the 'unique_id' of the inserted document"
    return put_doc_result


def execute_put_doc_data_query(
    query: APIQueryInterruptible,
    session_id,
    timeout_elapsed,
    doc_data,
    doc_type,
    doc_metadata,
    filename=None,
):
    if doc_data is not None and not isinstance(doc_data, str):
        raise TypeError("doc_data must be textual data")

    exec_args_array = [
        f"SESSION_ID={session_id}",
    ]
    if doc_type:
        exec_args_array.append(f"-doc_type={doc_type}")

    if doc_metadata is not None:
        exec_args_array.append(f"-metadata={json.dumps(doc_metadata, ensure_ascii=False)}")

    if doc_data is not None:
        # Keep document data as one explicitly quoted filesystem-API value.  Apart
        # from preserving whitespace, the quotes prevent the generated shell
        # dispatcher from interpreting characters in a long base64 payload
        # while it extracts doc_data from the argument list.
        escaped_doc_data = doc_data.replace("\\", "\\\\").replace('"', '\\"')
        exec_args_array.append(f'doc_data="{escaped_doc_data}"')
    if filename is not None:
        exec_args_array.append(f"-filename={json.dumps(str(filename), ensure_ascii=False)}")
    exec_args = " ".join(exec_args_array)

    status, timeout_elapsed = query.execute(timeout_elapsed, exec_args)
    if not status:
        raise RuntimeError(
            f"Cannot put the entire doc from document data into the rag_doc_dispatcher, status: {status}, elapsed timeout: {timeout_elapsed}"
        )

    # TODO Reconsile timeout_elapsed and wait for pipe creation sleep duration and cycles
    status, result, timeout_elapsed = query.wait_result(
        timeout_elapsed, session_id, 0.1, timeout_elapsed / 0.1, False
    )
    if not status:
        raise RuntimeError(
            f"Cannot put the entire doc from document data into the rag_doc_dispatcher: waiting of result failed, status: {status}, result: {result}, elapsed timeout: {timeout_elapsed}"
        )

    put_doc_result = json.loads(result)
    if put_doc_result["error_code"] != 0:
        raise RuntimeError(
            f"Cannot put the entire doc from document data into the rag_doc_dispatcher, error: {put_doc_result['error_msg']}"
        )

    assert (
        "unique_id" in put_doc_result.keys()
    ), "put_doc_data must return the 'unique_id' of the inserted document"
    return put_doc_result


def execute_attach_doc_chunks_query(
    query: APIQueryInterruptible,
    session_id,
    timeout_elapsed,
    doc_unique_id,
    doc_type,
    chunks_metadata,
    chunk_data_array,
):
    # execute query
    chunk_unique_ids = []
    chunk_metadata = []
    for chunk_num, ch in enumerate(chunk_data_array):
        exec_args_array = [
            f"SESSION_ID={session_id}",
            f"-doc_id={doc_unique_id}",
        ]
        single_chunk_metadata = _metadata_for_chunk(chunks_metadata, chunk_num)

        exec_args_array.append(
            f"-metadata={json.dumps(single_chunk_metadata, ensure_ascii=False)}"
        )
        exec_args_array.append(f"doc_data={ch}")
        exec_args = " ".join(exec_args_array)

        status, timeout_elapsed = query.execute(timeout_elapsed, exec_args)
        if not status:
            raise RuntimeError(
                f"Cannot attach chunk num: {chunk_num} to the doc_id: {doc_unique_id} using the rag_doc_dispater, status: {status}, elapsed timeout: {timeout_elapsed}"
            )

        # TODO Reconsile timeout_elapsed and wait for pipe creation sleep duration and cycles
        status, result, timeout_elapsed = query.wait_result(
            timeout_elapsed, session_id, 0.1, timeout_elapsed / 0.1, False
        )
        if not status:
            raise RuntimeError(
                f"Cannot attach chunk num: {chunk_num} to the doc_id: {doc_unique_id} using the rag_doc_dispater: waiting of result failed, status: {status}, result: {result}, elapsed timeout: {timeout_elapsed}"
            )

        attach_chunk_result = json.loads(result)
        if attach_chunk_result["error_code"] != 0:
            raise RuntimeError(
                f"Cannot attach chunk num: {chunk_num} to the doc_id: {doc_unique_id} using the rag_doc_dispater, error: {attach_chunk_result['error_msg']}"
            )

        assert (
            "unique_id" in attach_chunk_result.keys()
        ), "attach_chunk must return the 'unique_id' of the inserted chunk"
        chunk_unique_ids.append(str(attach_chunk_result["unique_id"]))
        chunk_metadata.append(
            {
                "doc_id": doc_unique_id,
                "chunk_num": chunk_num,
                "chunk_id": attach_chunk_result["unique_id"],
            }
        )
    return chunk_unique_ids, chunk_metadata


def execute_delete_doc_query(
    query: APIQueryInterruptible,
    session_id,
    timeout_elapsed,
    doc_id,
    doc_metadata,
):
    parse_id_ranges(str(doc_id))
    exec_args = " ".join(
        [
            f"SESSION_ID={session_id}",
            f"-ids={doc_id}",
            f"-metadata={json.dumps(doc_metadata or '', ensure_ascii=False)}",
        ]
    )
    status, timeout_elapsed = query.execute(timeout_elapsed, exec_args)
    if not status:
        raise RuntimeError(
            f"Cannot delete the doc by id: {doc_id} using the rag_doc_dispater, status: {status}, elapsed timeout: {timeout_elapsed}, session: {session_id}"
        )

    # TODO Reconsile timeout_elapsed and wait for pipe creation sleep duration and cycles
    status, result, timeout_elapsed = query.wait_result(
        timeout_elapsed, session_id, 0.1, timeout_elapsed / 0.1, False
    )
    if not status:
        raise RuntimeError(
            f"Cannot delete the doc by id: {doc_id} using the rag_doc_dispater: waiting of result failed, status: {status}, result: {result}, elapsed timeout: {timeout_elapsed}, session: {session_id}"
        )

    delete_doc_result = json.loads(result)
    if delete_doc_result["error_code"] != 0:
        raise RuntimeError(
            f"Cannot delete the doc by id: {doc_id} using the rag_doc_dispater, error: {delete_doc_result['error_msg']}"
        )

    return delete_doc_result


def execute_get_docs_query(
    query: APIQueryInterruptible,
    session_id,
    timeout_elapsed,
    offset,
    limit,
):
    exec_args = " ".join(
        [
            f"SESSION_ID={session_id}",
            f"offset={offset}",
            f"limit={limit}",
        ]
    )
    status, timeout_elapsed = query.execute(timeout_elapsed, exec_args)
    if not status:
        raise RuntimeError(
            f"Cannot execute get_docs using the rag_doc_dispatcher, status: {status}, elapsed timeout: {timeout_elapsed}, session: {session_id}"
        )

    status, result, timeout_elapsed = query.wait_result(
        timeout_elapsed, session_id, 0.1, timeout_elapsed / 0.1, False
    )
    if not status:
        raise RuntimeError(
            f"Cannot get documents using the rag_doc_dispatcher: waiting for result failed, status: {status}, result: {result}, elapsed timeout: {timeout_elapsed}, session: {session_id}"
        )

    try:
        return json.loads(result)
    except json.JSONDecodeError as ex:
        raise RuntimeError(
            f"The rag_doc_dispatcher returned invalid JSON for get_docs: {result}"
        ) from ex


def execute_sync_query(
    query: APIQueryInterruptible,
    session_id,
    timeout_elapsed,
):
    exec_args = f"SESSION_ID={session_id}"
    status, timeout_elapsed = query.execute(timeout_elapsed, exec_args)
    if not status:
        raise RuntimeError(
            f"Cannot execute sync using the rag_doc_dispatcher, status: {status}, "
            f"elapsed timeout: {timeout_elapsed}, session: {session_id}"
        )

    status, result, timeout_elapsed = query.wait_result(
        timeout_elapsed, session_id, 0.1, timeout_elapsed / 0.1, False
    )
    if not status:
        raise RuntimeError(
            "Cannot synchronize the rag_doc_dispatcher: waiting for result failed, "
            f"status: {status}, result: {result}, elapsed timeout: "
            f"{timeout_elapsed}, session: {session_id}"
        )

    try:
        return json.loads(result)
    except json.JSONDecodeError as ex:
        raise RuntimeError(
            f"The rag_doc_dispatcher returned invalid JSON for sync: {result}"
        ) from ex


def execute_read_ids(query: APIQueryInterruptible,
    session_id,
    timeout_elapsed,
    ids: list[str]
) -> dict[str, str]:
    docs_content = {}
    parallel_timeouts = []
    for id in ids:
        session_id_per_doc_id = f"{session_id}_{id}"
        exec_args = " ".join(
            [
                f"SESSION_ID={session_id_per_doc_id}",
                f"id={id}",
            ]
        )
        status, timeout_elapsed = query.execute(timeout_elapsed, exec_args)
        if not status:
            raise RuntimeError(
                f"Cannot execute execute_read_ids using the rag_doc_dispatcher, status: {status}, elapsed timeout: {timeout_elapsed}, session: {session_id_per_doc_id}, requested id: {id}"
            )
        parallel_timeouts.append(timeout_elapsed)

    for id, timeout_elapsed in zip(ids, parallel_timeouts):
        session_id_per_doc_id = f"{session_id}_{id}"
        status, result, timeout_elapsed = query.wait_result(
            timeout_elapsed, session_id_per_doc_id, 0.1, timeout_elapsed / 0.1, False
        )
        if not status:
            raise RuntimeError(
                f"Cannot read documents using the rag_doc_dispatcher: waiting for result failed, status: {status}, result: {result}, elapsed timeout: {timeout_elapsed}, session: {session_id_per_doc_id}, requested id: {id}"
            )

        docs_content[id] = str(result)
    return docs_content


def get_last_query_version(api_query_lhs, api_query_rhs):
    lhs = Path(api_query_lhs["Query"]).name
    rhs = Path(api_query_rhs["Query"]).name

    valid_version_re = re.compile(r"^(v\d*(\.\d+)*)$")
    if not valid_version_re.match(lhs):
        raise RuntimeError(
            f"get_last_query_version failed as lhs has incorrect version: {lhs}, check: {api_query_lhs}"
        )
    if not valid_version_re.match(rhs):
        raise RuntimeError(
            f"get_last_query_version failed as rhs has incorrect version: {rhs}, check: {api_query_rhs}"
        )
    return (
        api_query_lhs
        if StrictVersion(lhs[1:]) >= StrictVersion(rhs[1:])
        else api_query_rhs
    )
