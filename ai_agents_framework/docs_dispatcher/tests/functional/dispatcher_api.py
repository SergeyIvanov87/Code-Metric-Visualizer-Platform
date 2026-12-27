#!/usr/bin/python

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from api_fs_query import APIQuery, APIQueryInterruptible
from fs_api_wrappers import execute_put_doc_query
from api_schema_utils import compose_api_queries_pipe_names
from settings import Settings
from utils import get_api_queries


API_ROOT = Path("/API")
DATA_ROOT = Path("/package/test_data")
STORAGE_ROOT = Path(os.getenv("PERSISTENT_STORAGE_DIR", "/mnt")) / "file_storage"

global_settings = Settings()
API_QUERIES = get_api_queries(str(API_ROOT), global_settings.domain_name_api_entry)


def query_schema(name: str) -> dict:
    assert name in API_QUERIES, f"API schema '{name}' must be present in {API_ROOT}"
    return API_QUERIES[name]


def api_query(name: str) -> APIQuery:
    return APIQuery(compose_api_queries_pipe_names(global_settings.api_dir, query_schema(name)))


def new_session_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


def execute_json_api(name: str, args: dict[str, object] | None = None) -> Any:
    raw_result = execute_text_api(name, args)
    try:
        return json.loads(raw_result)
    except json.JSONDecodeError as exc:
        pytest.fail(f"API query '{name}' returned non-JSON result: {raw_result!r}. Error: {exc}")


def execute_text_api(name: str, args: dict[str, object] | None = None) -> str:
    args = dict(args or {})
    session_id = str(args.pop("SESSION_ID", new_session_id(name)))
    exec_args = " ".join([f"SESSION_ID={session_id}", *[f"{key}={value}" for key, value in args.items()]])

    query = api_query(name)
    assert query.wait_until_valid(0.1, 100, True), f"API query '{name}' did not become ready"
    query.execute(exec_args)
    return query.wait_result(session_id, 0.1, 300, True)


def data_text(name: str) -> str:
    return (DATA_ROOT / name).read_text(encoding="utf-8")

def data_text_path(file_uri: str) -> Path:
    return DATA_ROOT / file_uri


def api_safe_payload(text: str) -> str:
    # Generated FS API scripts split request data by shell words, so fixture data used
    # through the API must avoid spaces while preserving enough content to validate flow.
    return text.strip().replace(" ", "_")


def record_dir(record_id: int) -> Path:
    return STORAGE_ROOT / str(record_id)


def storage_file(record_dir: Path) -> Path:
    payload = record_dir / "payload.storage_bin"
    assert payload.is_file(), f"Expected storage payload file {payload}"
    return payload


def read_int(path: Path) -> int:
    return int(path.read_text(encoding="utf-8").strip())


def storage_record_ids() -> set[int]:
    if not STORAGE_ROOT.exists():
        return set()
    return {int(entry.name) for entry in STORAGE_ROOT.iterdir() if entry.is_dir() and entry.name.isdigit()}


def assert_document_storage(
    record_id: int,
    document_data: str,
    *,
    metadata: str | None = None,
    doc_type: str | None = None,
) -> None:
    directory = record_dir(record_id)
    assert directory.is_dir()

    payload_file = storage_file(directory)
    assert payload_file.read_bytes() == document_data.encode("utf-8")
    assert read_int(directory / "parentId") == record_id
    assert read_int(directory / "offset") == 0
    assert read_int(directory / "size") == len(document_data.encode("utf-8"))
    if metadata is not None:
        assert (directory / "metadata").read_text(encoding="utf-8") == metadata
    if doc_type is not None:
        assert (directory / "doc_type").read_text(encoding="utf-8") == doc_type


def assert_chunk_storage(
    record_id: int,
    parent_id: int,
    parent_data: str,
    chunk_data: str,
    metadata: str,
) -> None:
    directory = record_dir(record_id)
    assert directory.is_dir()

    payload_file = storage_file(directory)
    assert payload_file.read_bytes() == b""

    expected_offset = parent_data.encode().index(chunk_data.encode())

    assert read_int(directory / "parentId") == parent_id
    assert read_int(directory / "offset") == expected_offset
    assert read_int(directory / "size") == len(chunk_data.encode("utf-8"))
    assert (directory / "metadata").read_text(encoding="utf-8") == metadata


def assert_storage_absent(*record_ids: int) -> None:
    for record_id in record_ids:
        assert not record_dir(record_id).exists()


def sync() -> dict:
    return execute_json_api("sync")


def assert_sync_is_clean(expected_storage_records: int | None = None) -> dict:
    payload = sync()

    assert payload["created"] == 0
    assert payload["updated"] == 0
    assert payload["deleted"] == 0

    storage_size = payload["storage size"]
    initial_db_records = payload["initial DB records"]
    assert initial_db_records == storage_size
    if expected_storage_records is not None:
        assert storage_size == expected_storage_records
    return payload


def put_doc_by_uri(file_uri: str, metadata: str = "test_metadata", doc_type: str | None = None, preserveOriginal: int = 1) -> int:
    session_id = new_session_id("put_doc")
    query = APIQueryInterruptible(
        compose_api_queries_pipe_names(global_settings.api_dir, query_schema("put_doc"))
    )
    assert query.wait_until_valid(0.1, 100, True)
    payload = execute_put_doc_query(query, session_id, 30, file_uri, doc_type, metadata, preserveOriginal=preserveOriginal)
    assert payload["error_code"] == 0, payload
    assert "unique_id" in payload
    return int(payload["unique_id"])


def put_doc_as_doc_data(document_data: str, metadata: str = "test_metadata", doc_type: str = "txt", filename=None) -> int:
    parameters = {"-metadata": metadata, "doc_data": document_data, "-doc_type": doc_type}
    if filename is not None:
        parameters["-filename"] = json.dumps(filename, ensure_ascii=False)
    payload = execute_json_api(
        "put_doc_data",
        parameters,
    )
    assert payload["error_code"] == 0, payload
    assert "unique_id" in payload
    return int(payload["unique_id"])


def attach_chunk(doc_id: int, chunk_data: str, metadata: str) -> int:
    payload = execute_json_api(
        "attach_doc_chunk",
        {
            "-doc_id": doc_id,
            "-metadata": metadata,
            "doc_data": chunk_data,
        },
    )
    assert payload["error_code"] == 0, payload
    assert "unique_id" in payload
    return int(payload["unique_id"])


def delete_docs(record_ids: int | list[int]) -> dict:
    ids = [record_ids] if isinstance(record_ids, int) else record_ids
    payload = execute_json_api(
        "delete_doc",
        {
            "-ids": ",".join(str(record_id) for record_id in ids),
            "-metadata": "functional_delete",
        },
    )
    assert payload["error_code"] == 0, payload
    return payload


def create_storage_document(record_id: int, file_uri: str, content: str) -> None:
    directory = record_dir(record_id)
    directory.mkdir(mode=0o777, parents=True, exist_ok=False)
    (directory / "payload.storage_bin").write_text(content, encoding="utf-8")
    (directory / "file_uri").write_text(file_uri, encoding="utf-8")
    (directory / "parentId").write_text(str(record_id), encoding="utf-8")
    (directory / "offset").write_text("0", encoding="utf-8")
    (directory / "size").write_text(str(len(content.encode("utf-8"))), encoding="utf-8")


def create_storage_chunk(record_id: int, parent_id: int, parent_file_uri: str, parent_data: str, chunk_data: str) -> None:
    directory = record_dir(record_id)
    directory.mkdir(mode=0o777, parents=True, exist_ok=False)
    (directory / "payload.storage_bin").touch()
    (directory / "file_uri").write_text(parent_file_uri, encoding="utf-8")
    (directory / "parentId").write_text(str(parent_id), encoding="utf-8")
    (directory / "offset").write_text(str(parent_data.encode().index(chunk_data.encode())), encoding="utf-8")
    (directory / "size").write_text(str(len(chunk_data.encode("utf-8"))), encoding="utf-8")
    (directory / "metadata").write_text("", encoding="utf-8")
