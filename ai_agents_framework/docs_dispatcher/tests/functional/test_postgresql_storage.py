"""Check the PostgreSQL metadata written by the dispatcher and file sync access."""

from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import dispatcher_api as api
from interfaces_impl.access.postgresql import PostgresqlAccessRecordEntry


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
            "chunks": ["chunk_id", "parent_id", "chunk_index", "generation_id", "chunk_hash", "roi", "metadata"],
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
        assert chunk_id == f"{doc}:0:{expected_hash.hex()}"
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
            kept = access.upsert_chunk(parent, old_generation, 0, region_hash, bbox, {"source": "fixture"})
            stale = access.upsert_chunk(
                parent, old_generation, 1, stale_hash, {"type": "byte_range", "offset": 1, "size": 2}
            )
            assert kept == f"{parent}:0:{region_hash.hex()}"
            assert access.get_chunks([kept])[kept]["generation_id"] == old_generation

            new_hash = sha256(b"second version").digest()
            assert (changed_id := access.begin_file_sync(path, new_hash, "application/pdf")) is not None
            new_parent, generation = changed_id
            assert new_parent == parent and generation != old_generation
            assert access.get_chunks([kept, stale]) == {}
            assert set(access.get_chunks([kept, stale], include_stale=True)) == {kept, stale}
            assert access.upsert_chunk(parent, old_generation, 0, region_hash, bbox) is None
            assert access.delete_stale_chunks(parent, old_generation) == []

            moved = {**bbox, "page": 2}
            assert access.upsert_chunk(parent, generation, 0, region_hash, moved, {"source": "updated"}) == kept
            assert access.delete_stale_chunks(parent, generation) == [stale]
            hit = access.get_chunks([kept, stale], include_stale=True)
            assert set(hit) == {kept}
            assert hit[kept]["filepath"] == path and hit[kept]["file_hash"] == new_hash
            assert hit[kept]["roi"] == moved and hit[kept]["metadata"] == {"source": "updated"}
            assert hit[kept]["generation_id"] == generation
            assert access.delete_stale_chunks(parent, generation) == []
        finally:
            with postgres_connection.cursor() as cursor:
                cursor.execute("DELETE FROM files WHERE filepath = %s", (path,))
