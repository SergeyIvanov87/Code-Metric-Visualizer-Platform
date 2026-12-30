"""Check the PostgreSQL metadata written by the dispatcher and file sync access."""

from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from threading import Barrier, Event
from uuid import uuid4

import dispatcher_api as api
import pytest
from psycopg2 import sql
from sqlalchemy import event, inspect
from sqlalchemy.engine import make_url
from interfaces import RuntimeConfig
from interfaces_impl.access.postgresql import PostgresqlAccessRecordEntry, database
from interfaces_impl.store.persistent import PersistentStorageRecordEntry
from postgresql_persistent.backend import PostgresqlPersistentBackend


@pytest.mark.parametrize(
    ("doc_type", "expected_mime_type", "filename"),
    [
        ("txt", "text/plain", "shared-name.txt"),
        ("text/markdown", "text/markdown", "shared-name.txt"),
        ("base64,txt,code", "text/plain", "shared-name.cpp"),
    ],
)
def test_persistent_payloads_use_distinct_paths_and_store_chunk_rois(
    created_record_ids, postgres_connection, doc_type, expected_mime_type, filename,
):
    data = "α_first_second"
    input_data, input_chunk = data, "first"
    if doc_type.startswith("base64,"):
        input_data = b64encode(data.encode()).decode("ascii")
        input_chunk = b64encode(b"first").decode("ascii")
    doc = api.put_doc_as_doc_data(input_data, filename=filename, doc_type=doc_type)
    duplicate = api.put_doc_as_doc_data(input_data, filename=filename, doc_type=doc_type)
    created_record_ids.extend([doc, duplicate])
    chunk = api.attach_chunk(doc, input_chunk, "chunk_metadata")
    created_record_ids.append(chunk)

    with postgres_connection.cursor() as cursor:
        cursor.execute("""
            SELECT table_name, array_agg(column_name::text ORDER BY ordinal_position)
            FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name IN ('files', 'chunks')
            GROUP BY table_name
        """)
        assert dict(cursor.fetchall()) == {
            "files": ["id", "filepath", "file_hash", "generation_id", "mime_type", "updated_at"],
            "chunks": ["chunk_id", "parent_id", "generation_id", "chunk_hash", "roi", "metadata"],
        }
        cursor.execute("""
            SELECT id, filepath, file_hash, mime_type, generation_id
            FROM files WHERE id IN (%s, %s) ORDER BY id
        """, (doc, duplicate))
        files = cursor.fetchall()
        assert len(files) == 2
        for row, expected_id in zip(files, (doc, duplicate)):
            file_id, path, file_hash, mime_type, _ = row
            assert file_id == expected_id
            assert Path(path) == api.record_dir(expected_id) / "payload.storage_bin"
            assert bytes(file_hash) == sha256(data.encode()).digest()
            assert mime_type == expected_mime_type
            assert api.execute_json_api("get_doc_info", {"-doc_ids": file_id})[str(file_id)]["info"]["file_uri"] == filename

        cursor.execute("""
            SELECT chunk_id, generation_id, chunk_hash, roi, metadata
            FROM chunks WHERE parent_id = %s
        """, (doc,))
        chunk_id, generation, chunk_hash, roi, metadata = cursor.fetchone()
        expected_hash = sha256(b"first").digest()
        assert chunk_id == str(chunk)
        assert str(generation) == api.read_storage_record(chunk)["generation_id"]
        assert generation == files[0][-1]
        assert bytes(chunk_hash) == expected_hash
        assert roi == {"type": expected_mime_type, "offset": len("α_".encode()), "size": 5}
        assert metadata == {"comment": "chunk_metadata"}

        assert api.execute_text_api("read_id", {"id": chunk}) == "first"
        assert api.delete_docs(doc)["deleted from DB"] == 2
        cursor.execute("SELECT COUNT(*) FROM chunks WHERE parent_id = %s", (doc,))
        assert cursor.fetchone() == (0,)


def test_byte_range_roi_rejects_images_on_attach_and_read(created_record_ids):
    doc = api.put_doc_as_doc_data("parent_chunk", doc_type="image,png", filename="image.png")
    created_record_ids.append(doc)
    result = api.execute_json_api("attach_doc_chunk", {"-doc_id": doc, "doc_data": "chunk"})
    assert result["error_code"] != 0
    assert "byte-range ROI is unsupported for parent MIME type image/png" in result["error_msg"]

    chunk = doc + 1
    api.create_storage_chunk(chunk, doc, "parent_chunk", "chunk")
    created_record_ids.append(chunk)
    result = api.execute_json_api("read_id", {"id": f"{doc},{chunk}"})
    assert result["unprocessed"] == [chunk]
    assert "byte-range ROI is unsupported for parent MIME type image/png" in result["records"][str(chunk)]["error_msg"]


def test_concurrent_first_access_initializes_schema_once(database_config, postgres_connection):
    schema_name = f"concurrent_init_{uuid4().hex}"
    options = database_config.options
    db_uri = make_url(options["db_uri"]).update_query_dict({"options": f"-c search_path={schema_name}"})
    engine = database.create_engine(
        Path(options["db_login_secret"]), Path(options["db_pwd_secret"]), db_uri.render_as_string(),
    )
    engine.update_execution_options(isolation_level="REPEATABLE READ")
    ready = Barrier(2, timeout=15)

    @event.listens_for(engine, "before_cursor_execute")
    def wait_for_schema_lookups(connection, cursor, statement, parameters, context, executemany):
        if "pg_advisory_xact_lock" in statement:
            ready.wait()

    with postgres_connection.cursor() as cursor:
        cursor.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema_name)))
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                first = executor.submit(database.initialize_schema, engine)
                second = executor.submit(database.initialize_schema, engine)
                first.result(timeout=20)
                second.result(timeout=20)
            schema = inspect(engine)
            assert set(schema.get_table_names()) == {"files", "chunks"}
            assert schema.has_sequence("doc_storage_record_id_seq")
        finally:
            engine.dispose()
            cursor.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema_name)))


def test_sync_leaves_orphan_records_in_storage(created_record_ids, database_config, postgres_connection):
    with PostgresqlAccessRecordEntry.create_instance(database_config) as access:
        (uid,) = access.create_unique_ids()

    created_record_ids.append(uid)
    api.create_storage_document(uid, "orphan.txt", "orphan")
    orphan = api.read_storage_record(uid)
    orphan["parent_id"] = 0
    api.write_storage_record(uid, orphan)

    result = api.sync()
    assert result["error_code"] == 0 and result["created"] == 0
    assert api.read_storage_record(uid)["parent_id"] == 0
    with postgres_connection.cursor() as cursor:
        cursor.execute("SELECT id FROM files WHERE id = %s", (uid,))
        assert cursor.fetchone() is None
        cursor.execute("SELECT chunk_id FROM chunks WHERE chunk_id = %s", (str(uid),))
        assert cursor.fetchone() is None


def test_parallel_writers_release_postgresql_before_storage(
    created_record_ids, database_config, postgres_connection, monkeypatch,
):
    parent = api.put_doc_as_doc_data("first_second")
    created_record_ids.append(parent)
    config = RuntimeConfig({**database_config.options, "storage_uri": str(api.STORAGE_ROOT)}, database_config.spec_path)
    writers_ready = Barrier(5, timeout=15)
    release = Event()
    booked_ids = []
    write_file = PersistentStorageRecordEntry.init_record_from_data

    def pause_after_storage(record_id):
        created_record_ids.append(record_id)
        booked_ids.append(record_id)
        writers_ready.wait()
        assert release.wait(15)

    def paused_file(store, file_uri, record_id, data, **options):
        record = write_file(store, file_uri, record_id, data, **options)
        pause_after_storage(record_id)
        return record

    monkeypatch.setattr(PersistentStorageRecordEntry, "init_record_from_data", paused_file)

    def put_document(payload):
        with PostgresqlPersistentBackend.create_instance(config) as backend:
            return backend.put_doc_by_data("parallel.txt", payload)

    def attach_chunk(payload):
        with PostgresqlPersistentBackend.create_instance(config) as backend:
            return backend.attach_doc_chunk(parent, payload)

    with ThreadPoolExecutor(max_workers=4) as executor:
        jobs = [
            executor.submit(put_document, payload)
            for payload in (b"new_file_one", b"new_file_two")
        ] + [
            executor.submit(attach_chunk, payload)
            for payload in (b"first", b"second")
        ]
        try:
            writers_ready.wait()
            assert len(set(booked_ids)) == 4
            assert all(api.read_storage_record(uid) for uid in booked_ids)
            with postgres_connection.cursor() as cursor:
                cursor.execute("BEGIN")
                try:
                    cursor.execute("LOCK TABLE files, chunks IN ACCESS EXCLUSIVE MODE NOWAIT")
                    cursor.execute("SELECT id FROM files WHERE id = ANY(%s)", (booked_ids,))
                    assert cursor.fetchall() == []
                    cursor.execute("SELECT chunk_id FROM chunks WHERE chunk_id = ANY(%s)", ([str(uid) for uid in booked_ids],))
                    assert cursor.fetchall() == []
                finally:
                    cursor.execute("ROLLBACK")
        finally:
            release.set()

        assert {job.result(timeout=15)["unique_id"] for job in jobs} == set(booked_ids)

    with postgres_connection.cursor() as cursor:
        cursor.execute("SELECT id FROM files WHERE id = ANY(%s)", (booked_ids,))
        files = {uid for uid, in cursor}
        cursor.execute("SELECT chunk_id FROM chunks WHERE parent_id = %s", (parent,))
        chunks = {int(uid) for uid, in cursor}
        assert len(files) == len(chunks) == 2
        assert files | chunks == set(booked_ids)
