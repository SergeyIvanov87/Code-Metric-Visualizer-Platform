"""Public API regressions requiring a seeded database or bounded document volume."""

import os
import tempfile

import pytest

import dispatcher_api as api


def test_pre_type_schema_upgrades_at_startup(created_record_ids):
    assert api.execute_text_api("read_id", {"id": 1}) == "legacy"
    doc = api.put_doc_as_doc_data("new", doc_type="markdown")
    created_record_ids.append(doc)
    rows = {d["id"]: d for d in api.execute_json_api("get_docs")["docs"]}
    assert rows[1] == {"id": 1, "file_uri": "legacy.txt", "type": "", "chunks": []}
    assert rows[doc]["type"] == "markdown"
    assert api.execute_text_api("read_id", {"id": doc}) == "new"


def leave_one_block_on_test_volume(file):
    # A short payload fits, then writing its record fields runs out of space.
    fs = os.fstatvfs(file.fileno())
    assert fs.f_blocks * fs.f_frsize == 8 * 1024**2
    os.posix_fallocate(file.fileno(), 0, (fs.f_bavail - 1) * fs.f_frsize)


@pytest.mark.parametrize("stage", ["database", "storage"])
@pytest.mark.parametrize("preserve", [0, 2])
def test_failed_uri_write_respects_source_ownership(stage, preserve, created_record_ids):
    source = api.STORAGE_ROOT / "staging.txt"
    original = " \nисходный документ\t\n".encode()
    source.write_bytes(original)
    before = api.storage_record_ids()
    try:
        args = {"-URI": str(source), "-preserveOriginal": preserve}
        with tempfile.TemporaryFile(dir=api.STORAGE_ROOT) as filler:
            if stage == "storage":
                leave_one_block_on_test_volume(filler)
                expected_error = "No space left"
            else:
                args["-doc_type"] = "t" * 256
                expected_error = "value too long"
            response = api.execute_json_api("put_doc", args)
        assert response["error_code"] != 0
        assert expected_error in response["error_msg"]
        assert api.storage_record_ids() == before
        if preserve:
            assert source.read_bytes() == original
        else:
            assert not source.exists()
        api.assert_sync_is_clean(len(before))
    finally:
        source.unlink(missing_ok=True)


def test_failed_inline_write_cleans_partial_record(created_record_ids):
    before = api.storage_record_ids()
    with tempfile.TemporaryFile(dir=api.STORAGE_ROOT) as filler:
        leave_one_block_on_test_volume(filler)
        result = api.execute_json_api("put_doc_data", {"-doc_type": "txt", "doc_data": "x"})
    assert result["error_code"] != 0
    assert "No space left" in result["error_msg"]
    assert api.storage_record_ids() == before
    api.assert_sync_is_clean(len(before))


def test_database_delete_failure_allows_retry(created_record_ids):
    doc = api.put_doc_as_doc_data("keep", filename="fail-first-delete.txt")
    created_record_ids.append(doc)
    result = api.execute_json_api("delete_doc", {"-ids": doc})
    assert result["error_code"] == 1 and result["not_found"] == []
    assert f"fixture refused deletion of id {doc}" in result["error_msg"]
    assert not api.record_dir(doc).exists()
    assert api.execute_json_api("get_doc_info", {"-doc_ids": doc})["inconsistent"] == [doc]
    retried = api.delete_docs(doc)
    assert retried["deleted from DB"] == 1 and retried["deleted from storage"] == 0


@pytest.mark.parametrize("block_chunk", [False, True])
def test_storage_delete_failure_reports_the_surviving_record(block_chunk, created_record_ids):
    doc = max(api.storage_record_ids(), default=0) + 1
    chunk = doc + 1
    api.create_storage_document(doc, "parent.txt", "parent")
    api.create_storage_chunk(chunk, doc, "parent.txt", "parent", "par")
    created_record_ids.extend([doc, chunk])
    assert api.sync()["created"] == 2
    blocked = chunk if block_chunk else doc
    directory = api.record_dir(blocked)
    directory.chmod(0o555)
    try:
        result = api.execute_json_api("delete_doc", {"-ids": doc})
        assert result["error_code"] == 1 and result["not_found"] == []
        assert f"[{blocked}]" in result["error_msg"]
        assert directory.exists()
    finally:
        directory.chmod(0o777)
    assert doc in {row["id"] for row in api.execute_json_api("get_docs")["docs"]}
    assert api.delete_docs([doc, chunk])["deleted from DB"] == 2
    api.assert_storage_absent(doc, chunk)
