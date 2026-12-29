import shutil
import time
from hashlib import sha256
from uuid import uuid4

import dispatcher_api as api


def shield_special_symbols(doc_data_str):
    return doc_data_str.replace('"', '\\"')

def test_put_documents_create_matching_storage_records_use_doc_data(created_record_ids):
    doc_0 = api.api_safe_payload(api.data_text("doc_0.txt"))
    doc_1 = api.api_safe_payload(api.data_text("doc_1.txt"))

    before_ids = api.storage_record_ids()
    # need to shield each " with \"
    doc_0_id = api.put_doc_as_doc_data(shield_special_symbols(doc_0), filename='provided "document":txt')
    created_record_ids.append(doc_0_id)
    api.assert_document_storage(doc_0_id, doc_0)
    documents = api.execute_json_api("get_docs")["docs"]
    assert any(doc["id"] == doc_0_id and doc["file_uri"] == 'provided "document":txt' for doc in documents), documents
    api.assert_sync_is_clean(len(before_ids) + 1)

    # need to shield each " with \". Probably I need to put that into api.put_doc_as_doc_data
    doc_1_id = api.put_doc_as_doc_data(shield_special_symbols(doc_1))
    created_record_ids.append(doc_1_id)
    api.assert_document_storage(doc_1_id, doc_1)
    api.assert_sync_is_clean(len(before_ids) + 2)


def test_put_document_stores_metadata_unchanged_and_doc_type(created_record_ids):
    document_data = api.api_safe_payload(api.data_text("doc_0.txt"))
    metadata = "base64_is_only_metadata_here"
    doc_type = "txt"

    # need to shield each " with \". Probably I need to put that into api.put_doc_as_doc_data
    document_id = api.put_doc_as_doc_data(shield_special_symbols(document_data), metadata, doc_type)
    created_record_ids.append(document_id)

    api.assert_document_storage(
        document_id,
        document_data,
        metadata=metadata,
        doc_type=doc_type,
    )
    invalid = api.execute_json_api("put_doc_data", {"doc_data": "inline_without_type"})
    assert invalid["error_code"] == -1
    assert "doc_type is required" in invalid["error_msg"]
    missing_uri = api.execute_json_api("put_doc")
    assert missing_uri["error_code"] == -1
    assert "URI is required" in missing_uri["error_msg"]


def test_put_documents_as_uri_create_matching_storage_records(created_record_ids):
    doc_0 = api.data_text("doc_0.txt")
    doc_1 = api.data_text("doc_1.txt")
    doc_0_uri = api.data_text_path("doc_0.txt")
    doc_1_uri = api.data_text_path("doc_1.txt")

    before_ids = api.storage_record_ids()
    doc_0_dispatcher_available_uri = api.STORAGE_ROOT / "doc 0 with spaces.MD"
    shutil.copyfile(doc_0_uri, doc_0_dispatcher_available_uri)
    doc_0_id = api.put_doc_by_uri(doc_0_dispatcher_available_uri)
    created_record_ids.append(doc_0_id)
    assert doc_0_dispatcher_available_uri.read_text() == doc_0
    doc_0_dispatcher_available_uri.unlink(missing_ok=True)
    api.assert_document_storage(doc_0_id, doc_0, doc_type="md")
    api.assert_sync_is_clean(len(before_ids) + 1)

    doc_1_dispatcher_available_uri = api.STORAGE_ROOT / 'doc 1 "quoted" \\ path.txt'
    shutil.copyfile(doc_1_uri, doc_1_dispatcher_available_uri)
    doc_1_id = api.put_doc_by_uri(doc_1_dispatcher_available_uri, preserveOriginal=0)
    created_record_ids.append(doc_1_id)
    assert not doc_1_dispatcher_available_uri.exists()
    api.assert_document_storage(doc_1_id, doc_1)
    api.assert_sync_is_clean(len(before_ids) + 2)


def test_put_documents_with_chunks_create_matching_storage_records(created_record_ids):
    doc_0 = api.api_safe_payload(api.data_text("doc_0.txt"))
    doc_1 = api.api_safe_payload(api.data_text("doc_1.txt"))
    doc_0_chunk_0 = api.api_safe_payload(api.data_text("doc_0_chunk_0.txt"))
    doc_0_chunk_1 = api.api_safe_payload(api.data_text("doc_0_chunk_1.txt"))
    doc_1_chunk_0 = api.api_safe_payload(api.data_text("doc_1_chunk_0.txt"))
    doc_1_chunk_1 = api.api_safe_payload(api.data_text("doc_1_chunk_1.txt"))

    before_ids = api.storage_record_ids()
    doc_0_id = api.put_doc_as_doc_data(doc_0)
    doc_1_id = api.put_doc_as_doc_data(doc_1)
    created_record_ids.extend([doc_0_id, doc_1_id])

    chunk_specs = [
        (doc_0_id, "doc_0.txt", doc_0, doc_0_chunk_0, "chunk_0_for_doc_0"),
        (doc_0_id, "doc_0.txt", doc_0, doc_0_chunk_1, "chunk_1_for_doc_0"),
        (doc_1_id, "doc_1.txt", doc_1, doc_1_chunk_0, "chunk_0_for_doc_1"),
        (doc_1_id, "doc_1.txt", doc_1, doc_1_chunk_1, "chunk_1_for_doc_1"),
    ]

    for parent_id, parent_file_uri, parent_data, chunk_data, metadata in chunk_specs:
        chunk_id = api.attach_chunk(parent_id, chunk_data, metadata)
        created_record_ids.append(chunk_id)
        api.assert_chunk_storage(chunk_id, parent_id, parent_data, chunk_data, metadata)

    api.assert_sync_is_clean(len(before_ids) + 6)


def test_get_docs_returns_original_uris_chunk_ids_and_document_pagination(created_record_ids):
    suffix = uuid4().hex
    doc_0_uri = api.STORAGE_ROOT / f'get docs {suffix} "quoted" \\ 0.txt'
    doc_1_uri = api.STORAGE_ROOT / f"get_docs_{suffix}_1.txt"
    doc_0_data = "prefix_first_chunk_suffix"
    doc_1_data = "prefix_second_chunk_suffix"
    doc_0_uri.write_text(doc_0_data, encoding="utf-8")
    doc_1_uri.write_text(doc_1_data, encoding="utf-8")

    try:
        doc_0_id = api.put_doc_by_uri(str(doc_0_uri))
        created_record_ids.append(doc_0_id)
        doc_1_id = api.put_doc_by_uri(str(doc_1_uri))
        created_record_ids.append(doc_1_id)
    finally:
        doc_0_uri.unlink(missing_ok=True)
        doc_1_uri.unlink(missing_ok=True)

    doc_0_chunk_id = api.attach_chunk(doc_0_id, "first_chunk", "get_docs_doc_0_chunk")
    doc_1_chunk_id = api.attach_chunk(doc_1_id, "second_chunk", "get_docs_doc_1_chunk")
    last_chunk = api.attach_chunk(doc_0_id, "suffix", "last")
    created_record_ids.extend([doc_0_chunk_id, doc_1_chunk_id, last_chunk])

    all_documents_result = api.execute_json_api("get_docs")
    assert all_documents_result["offset"] == 0
    assert all_documents_result["limit"] == len(all_documents_result["docs"])
    assert all_documents_result["remaining"] == 0
    all_documents = all_documents_result["docs"]

    expected_doc_0 = {"id": doc_0_id, "file_uri": str(doc_0_uri), "type": "txt", "chunks": [doc_0_chunk_id, last_chunk]}
    expected_doc_1 = {"id": doc_1_id, "file_uri": str(doc_1_uri), "type": "txt", "chunks": [doc_1_chunk_id]}
    assert expected_doc_0 in all_documents
    assert expected_doc_1 in all_documents

    doc_0_position = all_documents.index(expected_doc_0)
    page_result = api.execute_json_api(
        "get_docs",
        {"offset": doc_0_position, "limit": 1},
    )
    assert page_result == {
        "offset": doc_0_position,
        "limit": 1,
        "remaining": len(all_documents) - doc_0_position - 1,
        "docs": [expected_doc_0],
        'error_code': 0,
    }
    assert api.execute_json_api("get_docs", {"offset": 0, "limit": 0}) == {
        "offset": 0,
        "limit": 0,
        "remaining": len(all_documents),
        "docs": [],
        'error_code': 0,
    }

    end = len(all_documents) + 1
    assert api.execute_json_api("get_docs", {"offset": end, "limit": 1}) == {
        "offset": end, "limit": 0, "remaining": 0, "docs": [], "error_code": 0,
    }


def test_get_doc_info_returns_complete_info_and_classifies_invalid_ids(created_record_ids):
    suffix = uuid4().hex
    document_uri = api.STORAGE_ROOT / f"get_doc_info_{suffix}.txt"
    document_data = "prefix_selected_chunk_suffix"
    document_uri.write_text(document_data, encoding="utf-8")

    try:
        document_id = api.put_doc_by_uri(str(document_uri), doc_type="markdown")
        created_record_ids.append(document_id)
    finally:
        document_uri.unlink(missing_ok=True)

    chunk_id = api.attach_chunk(document_id, "selected_chunk", "get_doc_info_chunk")
    created_record_ids.append(chunk_id)

    absent_id = int(time.time() * 1000)
    while absent_id in api.storage_record_ids():
        absent_id += 1

    result = api.execute_json_api(
        "get_doc_info",
        {"-doc_ids": f"{document_id},{document_id},{chunk_id},{absent_id}"},
    )

    assert result == {
        "error_code": 0,
        "found": [document_id],
        "inconsistent": [],
        "not_found": [chunk_id, absent_id],
        str(document_id): {
            "error_code": 0,
            "status": "success",
            "info": {
                "file_uri": str(document_uri),
                "type": "markdown",
                "chunks": [chunk_id],
            },
        },
        str(chunk_id): {
            "error_code": -1,
            "status": "The doc is absent or ID is incorrect",
        },
        str(absent_id): {
            "error_code": -1,
            "status": "The doc is absent or ID is incorrect",
        },
    }


def test_get_doc_info_recovers_info_for_inconsistent_documents(created_record_ids):
    suffix = uuid4().hex
    db_only_uri = api.STORAGE_ROOT / f"get_doc_info_db_only_{suffix}.txt"
    db_only_data = "prefix_database_chunk_suffix"
    db_only_uri.write_text(db_only_data, encoding="utf-8")

    try:
        db_only_id = api.put_doc_by_uri(str(db_only_uri), doc_type="json")
        created_record_ids.append(db_only_id)
    finally:
        db_only_uri.unlink(missing_ok=True)

    db_only_chunk_id = api.attach_chunk(
        db_only_id,
        "database_chunk",
        "get_doc_info_db_only_chunk",
    )
    created_record_ids.append(db_only_chunk_id)

    storage_only_id = int(time.time() * 1000)
    while (
        storage_only_id in api.storage_record_ids()
        or storage_only_id + 1 in api.storage_record_ids()
    ):
        storage_only_id += 2
    storage_only_chunk_id = storage_only_id + 1
    storage_only_uri = f"get_doc_info_storage_only_{suffix}.txt"
    storage_only_data = "prefix_storage_chunk_suffix"
    api.create_storage_document(storage_only_id, storage_only_uri, storage_only_data)
    stored_record = api.read_storage_record(storage_only_id)
    stored_record["metadata"]["doc_type"] = "pdf"
    stored_record["mime_type"] = "application/pdf"
    api.write_storage_record(storage_only_id, stored_record)
    api.create_storage_chunk(
        storage_only_chunk_id,
        storage_only_id,
        storage_only_data,
        "storage_chunk",
    )
    created_record_ids.extend([storage_only_id, storage_only_chunk_id])

    db_only_record_dir = api.record_dir(db_only_id)
    backup_id = storage_only_chunk_id + 1
    while api.record_dir(backup_id).exists():
        backup_id += 1
    db_only_backup_dir = api.record_dir(backup_id)

    # Keep the backup in the shared storage filesystem. Its name must remain
    # numeric because storage discovery interprets every directory as an ID.
    db_only_record_dir.rename(db_only_backup_dir)
    try:
        result = api.execute_json_api(
            "get_doc_info",
            {"-doc_ids": f"{db_only_id},{storage_only_id}"},
        )
    finally:
        db_only_backup_dir.rename(db_only_record_dir)

    assert result == {
        "error_code": 0,
        "found": [],
        "inconsistent": [db_only_id, storage_only_id],
        "not_found": [],
        str(db_only_id): {
            "error_code": 1,
            "status": "Not found in the doc storage: file storage",
            "info": {
                "file_uri": str(db_only_record_dir / "payload.storage_bin"),
                "type": "application/json",
                "chunks": [db_only_chunk_id],
            },
        },
        str(storage_only_id): {
            "error_code": 1,
            "status": "Not found in the doc storage: database",
            "info": {
                "file_uri": storage_only_uri,
                "type": "pdf",
                "chunks": [storage_only_chunk_id],
            },
        },
    }


def test_read_id_returns_document_and_chunk_context(created_record_ids):
    suffix = uuid4().hex
    document_uri = api.STORAGE_ROOT / f"read_id_{suffix}.txt"
    document_context = "prefix_first_chunk_middle_second_chunk_suffix"
    document_uri.write_text(document_context, encoding="utf-8")

    try:
        document_id = api.put_doc_by_uri(str(document_uri), doc_type="txt")
        created_record_ids.append(document_id)
    finally:
        document_uri.unlink(missing_ok=True)

    first_chunk_id = api.attach_chunk(document_id, "first_chunk", "read_id_first")
    second_chunk_id = api.attach_chunk(document_id, "second_chunk", "read_id_second")
    created_record_ids.extend([first_chunk_id, second_chunk_id])

    assert api.execute_text_api("read_id", {"id": document_id}) == document_context
    assert api.execute_text_api("read_id", {"id": first_chunk_id}) == "first_chunk"
    assert api.execute_text_api("read_id", {"id": second_chunk_id}) == "second_chunk"

    absent_id = int(time.time() * 1000)
    while absent_id in api.storage_record_ids():
        absent_id += 1
    assert api.execute_text_api("read_id", {"id": absent_id}) == "<Not found ID>"


def test_multiple_docs_deletion_removes_storage_records(created_record_ids):
    doc_0 = api.api_safe_payload(api.data_text("doc_0.txt"))
    doc_1 = api.api_safe_payload(api.data_text("doc_1.txt"))

    before_ids = api.storage_record_ids()
    doc_0_id = api.put_doc_as_doc_data(doc_0)
    doc_1_id = api.put_doc_as_doc_data(doc_1)
    created_record_ids.extend([doc_0_id, doc_1_id])

    delete_result = api.delete_docs([doc_0_id, doc_1_id])
    created_record_ids.clear()

    assert delete_result["deleted from DB"] == 2
    assert delete_result["deleted from storage"] == 2
    api.assert_storage_absent(doc_0_id, doc_1_id)
    api.assert_sync_is_clean(len(before_ids))


def test_docs_and_chunks_deletion_removes_whole_storage_tree(created_record_ids):
    doc_0 = api.api_safe_payload(api.data_text("doc_0.txt"))
    doc_0_chunk_0 = api.api_safe_payload(api.data_text("doc_0_chunk_0.txt"))
    doc_0_chunk_1 = api.api_safe_payload(api.data_text("doc_0_chunk_1.txt"))

    before_ids = api.storage_record_ids()
    doc_0_id = api.put_doc_as_doc_data(doc_0)
    chunk_0_id = api.attach_chunk(doc_0_id, doc_0_chunk_0, "chunk_0_for_doc_0")
    chunk_1_id = api.attach_chunk(doc_0_id, doc_0_chunk_1, "chunk_1_for_doc_0")
    created_record_ids.extend([doc_0_id, chunk_0_id, chunk_1_id])

    delete_result = api.delete_docs(doc_0_id)
    created_record_ids.clear()

    assert delete_result["deleted from storage"] == 3
    api.assert_storage_absent(doc_0_id, chunk_0_id, chunk_1_id)
    api.assert_sync_is_clean(len(before_ids))


def test_sync_recreates_db_records_added_to_storage(created_record_ids):

    before_ids = api.storage_record_ids()
    base_id = int(time.time() * 1000)
    while api.record_dir(base_id).exists() or api.record_dir(base_id + 1).exists():
        base_id += 2

    doc_id = base_id
    chunk_id = base_id + 1
    document_data = "manual_document_inserted_into_file_storage"
    chunk_data = "manual_document"

    api.create_storage_document(doc_id, "manual_doc.txt", document_data)
    api.create_storage_chunk(chunk_id, doc_id, document_data, chunk_data)
    created_record_ids.extend([doc_id, chunk_id])

    sync_result = api.sync()
    assert sync_result["created"] == 2
    api.assert_document_storage(doc_id, document_data)
    api.assert_chunk_storage(chunk_id, doc_id, document_data, chunk_data, "")
    api.assert_sync_is_clean(len(before_ids) + 2)

    # Recovery of explicit 64-bit IDs also advances the allocator.
    new_id = api.put_doc_as_doc_data("after_restore")
    created_record_ids.append(new_id)
    assert new_id > chunk_id > 2**31
    # Use a tester-owned storage record to model a lost file without relying
    # on the dispatcher's directory permissions.
    lost = new_id + 1
    api.create_storage_document(lost, "lost.txt", "lost")
    created_record_ids.append(lost)
    assert api.sync()["created"] == 1
    shutil.rmtree(api.record_dir(lost))
    file_record = api.read_storage_record(doc_id)
    file_record["mime_type"] = "application/json"
    file_record["metadata"]["doc_type"] = "application/json"
    api.write_storage_record(doc_id, file_record)
    chunk_record = api.read_storage_record(chunk_id)
    chunk_record["mime_type"] = file_record["mime_type"]
    chunk_record["roi"].update(type=file_record["mime_type"], offset=7, size=8)
    chunk_record["hash"] = sha256(b"document").hexdigest()
    api.write_storage_record(chunk_id, chunk_record)
    restored = lost + 1
    api.create_storage_document(restored, "added.txt", "addition")
    created_record_ids.append(restored)
    reconciled = api.sync()
    assert reconciled == {
        "error_code": 0, "created": 1, "updated": 2, "deleted": 1,
        "not_changed": len(before_ids) + 1, "initial DB records": len(before_ids) + 4,
        "storage size": len(before_ids) + 4,
    }
    documents = {row["id"]: row for row in api.execute_json_api("get_docs")["docs"]}
    assert documents[doc_id]["type"] == "application/json"
    assert restored in documents and lost not in documents
    assert api.execute_text_api("read_id", {"id": chunk_id}) == "document"
    api.assert_sync_is_clean()
