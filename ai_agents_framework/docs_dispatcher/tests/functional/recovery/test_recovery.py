"""Public API regressions requiring a database fault or bounded document volume."""

import os
import tempfile
from multiprocessing import get_context

import pytest

import dispatcher_api as api
from interfaces_impl.store.persistent import PersistentStorageRecordEntry


def leave_free_blocks(file, blocks):
    fs = os.fstatvfs(file.fileno())
    assert fs.f_blocks * fs.f_frsize == 8 * 1024**2
    os.posix_fallocate(file.fileno(), 0, (fs.f_bavail - blocks) * fs.f_frsize)


@pytest.mark.parametrize("stage", ["database", "storage"])
@pytest.mark.parametrize("preserve", [0, 2])
def test_failed_uri_write_respects_source_ownership(stage, preserve, created_record_ids, postgres_connection):
    source = api.STORAGE_ROOT / "staging.txt"
    original = " \nисходный документ\t\n".encode()
    source.write_bytes(original)
    before = api.storage_record_ids()
    try:
        args = {"-URI": str(source), "-preserveOriginal": preserve}
        if stage == "storage":
            with tempfile.TemporaryFile(dir=api.STORAGE_ROOT) as filler:
                # The copy needs a block for its payload. A same-volume move only needs space for metadata.
                leave_free_blocks(filler, int(bool(preserve)))
                expected_error = "No space left"
                response = api.execute_json_api("put_doc", args)
        else:
            args["-doc_type"] = "application/x-recovery-test"
            expected_error = "fixture_refuse_insert"
            with postgres_connection.cursor() as cursor:
                cursor.execute("""
                    ALTER TABLE files ADD CONSTRAINT fixture_refuse_insert
                    CHECK (mime_type <> 'application/x-recovery-test')
                """)
                try:
                    response = api.execute_json_api("put_doc", args)
                finally:
                    cursor.execute("ALTER TABLE files DROP CONSTRAINT fixture_refuse_insert")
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
        leave_free_blocks(filler, 1)
        result = api.execute_json_api("put_doc_data", {"-doc_type": "txt", "doc_data": "x"})
    assert result["error_code"] != 0
    assert "No space left" in result["error_msg"]
    assert api.storage_record_ids() == before
    api.assert_sync_is_clean(len(before))


def test_document_without_a_payload_cannot_be_published(tmp_path, monkeypatch):
    store = PersistentStorageRecordEntry(tmp_path)
    monkeypatch.setattr(PersistentStorageRecordEntry, "write_document", lambda entry, data: len(data))

    with pytest.raises(OSError, match="missing a regular payload file"):
        store.init_record_from_data("doc.txt", 1, b"content", parent_id=1)

    assert list(tmp_path.iterdir()) == []
    assert store.get_all_records() == {}


def test_interrupted_document_creation_never_exposes_numeric_directory(tmp_path, monkeypatch):
    store = PersistentStorageRecordEntry(tmp_path)
    write_fields = PersistentStorageRecordEntry.write_fields

    def interrupt_before_publication(entry, record):
        write_fields(entry, record)
        os._exit(73)

    monkeypatch.setattr(PersistentStorageRecordEntry, "write_fields", interrupt_before_publication)
    writer = get_context("fork").Process(
        target=store.init_record_from_data,
        args=("doc.txt", 1, b"content"),
        kwargs={"parent_id": 1},
    )
    writer.start()
    try:
        writer.join(timeout=10)
        assert writer.exitcode == 73
    finally:
        if writer.is_alive():
            writer.kill()
            writer.join()

    assert not (tmp_path / "1").exists()
    assert store.get_all_records() == {}


def test_database_delete_failure_allows_retry(created_record_ids, postgres_connection):
    doc = api.put_doc_as_doc_data("keep", filename="fail-first-delete.txt")
    created_record_ids.append(doc)
    chunk = api.attach_chunk(doc, "keep", "survives_failed_delete")
    created_record_ids.append(chunk)
    with postgres_connection.cursor() as cursor:
        cursor.execute("""
            CREATE SEQUENCE deletion_attempt;
            CREATE FUNCTION fail_first_marked_delete() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF nextval('deletion_attempt') = 1 THEN
                    RAISE EXCEPTION 'fixture refused deletion of id %', OLD.id;
                END IF;
                RETURN OLD;
            END;
            $$;
            CREATE TRIGGER reject_delete BEFORE DELETE ON files
                FOR EACH ROW EXECUTE FUNCTION fail_first_marked_delete();
        """)
        try:
            result = api.execute_json_api("delete_doc", {"-ids": doc})
            assert result["error_code"] == 1 and result["not_found"] == []
            assert f"fixture refused deletion of id {doc}" in result["error_msg"]
            api.assert_storage_absent(doc, chunk)
            info = api.execute_json_api("get_doc_info", {"-doc_ids": doc})
            assert info["inconsistent"] == [doc]
            assert info[str(doc)]["info"]["chunks"] == [chunk]
            retried = api.delete_docs(doc)
            assert retried["deleted from DB"] == 2 and retried["deleted from storage"] == 0
        finally:
            cursor.execute("""
                DROP TRIGGER reject_delete ON files;
                DROP FUNCTION fail_first_marked_delete();
                DROP SEQUENCE deletion_attempt;
            """)


@pytest.mark.parametrize("block_chunk", [False, True])
def test_storage_delete_failure_reports_the_surviving_record(block_chunk, created_record_ids):
    doc = max(api.storage_record_ids(), default=0) + 1
    chunk = doc + 1
    api.create_storage_document(doc, "parent.txt", "parent")
    api.create_storage_chunk(chunk, doc, "parent", "par")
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
    assert api.delete_docs(doc)["deleted from DB"] == 2
    api.assert_storage_absent(doc, chunk)
