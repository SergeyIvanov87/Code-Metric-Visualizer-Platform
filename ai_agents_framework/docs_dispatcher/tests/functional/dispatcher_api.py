#!/usr/bin/python

from __future__ import annotations

import json
import os
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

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


def read_storage_record(record_id: int) -> dict:
    directory = record_dir(record_id)
    main = json.loads((directory / "record.json").read_text(encoding="utf-8"))
    extension = json.loads((directory / "record_ext.json").read_text(encoding="utf-8"))
    assert set(main) == {"filepath", "hash", "generation_id", "mime_type", "metadata"}
    assert set(extension) == {"parent_id", "roi"}
    return {**main, **extension}


def write_storage_record(record_id: int, record: dict) -> None:
    directory = record_dir(record_id)
    main = record.copy()
    extension = {field: main.pop(field) for field in ("parent_id", "roi")}
    (directory / "record_ext.json").write_text(json.dumps(extension), encoding="utf-8")
    (directory / "record.json").write_text(json.dumps(main), encoding="utf-8")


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
    record = read_storage_record(record_id)
    assert set(record) == {"filepath", "hash", "generation_id", "mime_type", "parent_id", "roi", "metadata"}
    assert record["filepath"] == str(payload_file)
    assert record["hash"] == sha256(document_data.encode()).hexdigest()
    UUID(record["generation_id"])
    assert record["parent_id"] == record_id and record["roi"] == {}
    assert {path.name for path in directory.iterdir()} == {"record.json", "record_ext.json", "payload.storage_bin"}
    if metadata is not None:
        assert record["metadata"].get("comment", "") == metadata
    if doc_type is not None:
        assert record["metadata"]["doc_type"] == doc_type


def assert_chunk_storage(
    record_id: int,
    parent_id: int,
    parent_data: str,
    chunk_data: str,
    metadata: str,
) -> None:
    directory = record_dir(record_id)
    assert {path.name for path in directory.iterdir()} == {"record.json", "record_ext.json", "payload.storage_bin"}
    assert storage_file(directory).read_bytes() == b""
    record = read_storage_record(record_id)
    parent = read_storage_record(parent_id)
    expected_offset = parent_data.encode().index(chunk_data.encode())
    assert record == {
        "filepath": str(directory / "payload.storage_bin"), "hash": sha256(chunk_data.encode()).hexdigest(),
        "generation_id": parent["generation_id"], "mime_type": parent["mime_type"],
        "parent_id": parent_id,
        "roi": {"type": parent["mime_type"], "offset": expected_offset, "size": len(chunk_data.encode())},
        "metadata": {"comment": metadata} if metadata else {},
    }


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
    payload = directory / "payload.storage_bin"
    payload.write_text(content, encoding="utf-8")
    write_storage_record(record_id, {
        "filepath": str(payload), "hash": sha256(content.encode()).hexdigest(),
        "generation_id": str(uuid4()), "mime_type": "text/plain", "parent_id": record_id, "roi": {},
        "metadata": {"file_uri": file_uri, "doc_type": ""},
    })


def create_storage_chunk(record_id: int, parent_id: int, parent_data: str, chunk_data: str) -> None:
    directory = record_dir(record_id)
    directory.mkdir(mode=0o777, parents=True, exist_ok=False)
    (directory / "payload.storage_bin").touch()
    parent = read_storage_record(parent_id)
    write_storage_record(record_id, {
        "filepath": str(directory / "payload.storage_bin"), "hash": sha256(chunk_data.encode()).hexdigest(),
        "generation_id": parent["generation_id"], "mime_type": parent["mime_type"],
        "parent_id": parent_id, "metadata": {},
        "roi": {"type": parent["mime_type"], "offset": parent_data.encode().index(chunk_data.encode()),
                "size": len(chunk_data.encode())},
    })
