"""Check the PostgreSQL metadata written by the dispatcher and file sync access."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from threading import Barrier, Event
from uuid import uuid4

import dispatcher_api as api
from interfaces import RuntimeConfig
from interfaces_impl.access.postgresql import PostgresqlAccessRecordEntry
from interfaces_impl.store.persistent import PersistentStorageRecordEntry
from postgresql_persistent.backend import PostgresqlPersistentBackend


def test_persistent_payloads_use_distinct_paths_and_store_chunk_rois(created_record_ids, postgres_connection):
    filename = "shared-name.txt"
    data = "α_first_second"
    doc = api.put_doc_as_doc_data(data, filename=filename)
    duplicate = api.put_doc_as_doc_data(data, filename=filename)
    created_record_ids.extend([doc, duplicate])
    chunk = api.attach_chunk(doc, "first", "chunk_metadata")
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
            assert mime_type == "text/plain"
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
        assert roi == {"type": "byte_range", "offset": len("α_".encode()), "size": 5}
        assert metadata == {"comment": "chunk_metadata"}

        assert api.execute_text_api("read_id", {"id": chunk}) == "first"
        assert api.delete_docs(doc)["deleted from DB"] == 2
        cursor.execute("SELECT COUNT(*) FROM chunks WHERE parent_id = %s", (doc,))
        assert cursor.fetchone() == (0,)


def test_file_sync_reuses_chunks_and_rejects_stale_generations(database_config, postgres_connection):
    path = f"/sync-fixtures/{uuid4()}.pdf"
    region_hash = sha256(b"unchanged region").digest()
    stale_hash = sha256(b"removed region").digest()
    bbox = {"type": "bbox", "page": 1, "x1": 10, "y1": 20, "x2": 30, "y2": 40}
    with PostgresqlAccessRecordEntry.create_instance(database_config) as access:
        try:
            file_hash = sha256(b"first version").digest()
            parent, old_generation = access.begin_file_sync(path, file_hash, "application/pdf")
            assert access.begin_file_sync(path, file_hash, "application/pdf") is None
            kept = access.upsert_chunk(parent, old_generation, region_hash, bbox, {"source": "fixture"})
            moved = {**bbox, "page": 2}
            stale = access.upsert_chunk(
                parent, old_generation, region_hash, moved
            )
            trailing = access.upsert_chunk(
                parent, old_generation, stale_hash, {"type": "byte_range", "offset": 1, "size": 2}
            )
            assert kept != stale
            assert access.get_chunks([kept])[kept]["generation_id"] == old_generation

            new_hash = sha256(b"second version").digest()
            assert (changed_id := access.begin_file_sync(path, new_hash, "application/pdf")) is not None
            new_parent, generation = changed_id
            assert new_parent == parent and generation != old_generation
            assert access.get_chunks([kept, stale]) == {}
            assert set(access.get_chunks([kept, stale], include_stale=True)) == {kept, stale}
            assert access.upsert_chunk(parent, old_generation, region_hash, bbox) is None
            assert access.delete_stale_chunks(parent, old_generation) == []

            reordered = dict(reversed(list(bbox.items())))
            assert access.upsert_chunk(parent, generation, region_hash, reordered, {"source": "updated"}) == kept
            assert set(access.delete_stale_chunks(parent, generation)) == {stale, trailing}
            hit = access.get_chunks([kept, stale], include_stale=True)
            assert set(hit) == {kept}
            assert hit[kept]["filepath"] == path and hit[kept]["file_hash"] == new_hash
            assert hit[kept]["roi"] == bbox and hit[kept]["metadata"] == {"source": "updated"}
            assert hit[kept]["generation_id"] == generation
            assert access.delete_stale_chunks(parent, generation) == []
        finally:
            with postgres_connection.cursor() as cursor:
                cursor.execute("DELETE FROM files WHERE filepath = %s", (path,))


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
    write_chunk = PersistentStorageRecordEntry.attach_chunk

    def pause_after_storage(record_id):
        created_record_ids.append(record_id)
        booked_ids.append(record_id)
        writers_ready.wait()
        assert release.wait(15)

    def paused_file(store, file_uri, record_id, data, **options):
        record = write_file(store, file_uri, record_id, data, **options)
        pause_after_storage(record_id)
        return record

    def paused_chunk(store, parent_id, record_id, data, **options):
        records = write_chunk(store, parent_id, record_id, data, **options)
        pause_after_storage(record_id)
        return records

    monkeypatch.setattr(PersistentStorageRecordEntry, "init_record_from_data", paused_file)
    monkeypatch.setattr(PersistentStorageRecordEntry, "attach_chunk", paused_chunk)

    with PostgresqlPersistentBackend.create_instance(config) as backend, ThreadPoolExecutor(max_workers=4) as executor:
        jobs = [
            executor.submit(backend.put_doc_by_data, "parallel.txt", payload)
            for payload in (b"new_file_one", b"new_file_two")
        ] + [
            executor.submit(backend.attach_doc_chunk, parent, payload)
            for payload in (b"first", b"second")
        ]
        try:
            writers_ready.wait()
            assert len(set(booked_ids)) == 4
            assert all((api.record_dir(uid) / "record.json").is_file() for uid in booked_ids)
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
