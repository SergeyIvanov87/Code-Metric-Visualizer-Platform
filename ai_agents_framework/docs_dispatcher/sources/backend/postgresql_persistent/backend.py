"""PostgreSQL index and authoritative persistent file storage."""

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import unquote

from id_ranges import IdSelection, expand_ids

from interfaces import Backend, RecordSchema, RuntimeConfig
from interfaces.schema.index import ChunkEntry, FileEntry, IndexEntry, IndexId
from interfaces_impl.access.postgresql import PostgresqlAccessRecordEntry
from interfaces_impl.store.persistent import PersistentStorageRecordEntry


LOGICAL_FILE_URI_METADATA_KEY = "logical_file_uri"


def _logical_file_uri(file_uri: str | Path, metadata_text: str) -> str | Path:
    prefix = f"{LOGICAL_FILE_URI_METADATA_KEY}="
    for token in reversed((metadata_text or "").split(",")):
        if not token.startswith(prefix):
            continue
        encoded_uri = token[len(prefix):]
        if not encoded_uri:
            continue
        try:
            logical_file_uri = unquote(encoded_uri, encoding="utf-8", errors="strict")
        except UnicodeDecodeError:
            continue
        if logical_file_uri:
            return logical_file_uri
    return file_uri


@dataclass(frozen=True)
class PostgresqlPersistentBackend(Backend):
    config: RuntimeConfig
    store: PersistentStorageRecordEntry

    @classmethod
    @contextmanager
    def create_instance(cls, config: RuntimeConfig):
        with PersistentStorageRecordEntry.create_instance(config) as store:
            yield cls(config, store)

    def _access(self):
        return PostgresqlAccessRecordEntry.create_instance(self.config)

    def _reserve_id(self) -> int:
        with self._access() as access:
            (record_id,) = access.create_unique_ids()
        return record_id

    def _index_record(
        self, record_id: int, record: RecordSchema, parent: RecordSchema | None = None,
    ) -> None:
        try:
            with self._access() as access, access.transaction():
                if parent is None:
                    access.create_records_by_ids({record_id: FileEntry.from_record(record_id, record)})
                else:
                    access.ensure_file(FileEntry.from_record(record.parent_id, parent))
                    entry = ChunkEntry.from_record(record_id, record)
                    access.create_records_by_ids({entry.chunk_id: entry})
        except Exception as error:
            try:
                self.store.delete_records([record_id], cascade_delete=False)
            except Exception as cleanup_error:
                raise RuntimeError(f"{error}; rollback of record id={record_id} failed: {cleanup_error}") from error
            raise

    def _put_document(self, write_to_storage: Callable[[int], RecordSchema]) -> dict:
        record_id = self._reserve_id()
        with self.store.write_scope():
            record = write_to_storage(record_id)
            self._index_record(record_id, record)
        return {"unique_id": record_id}

    def put_doc_by_uri(
        self, file_uri: str | Path, metadata_text: str = "", doc_type: str = "txt", preserveOriginal: int = 1,
    ) -> dict:
        if file_uri is None:
            raise ValueError("file_uri is required when adding a document by URI")
        return self._put_document(lambda uid: self.store.init_record_from_path(
            file_uri, uid, logical_file_uri=_logical_file_uri(file_uri, metadata_text),
            metadata_text=metadata_text, doc_type=doc_type, preserveOriginal=preserveOriginal,
        ))

    def put_doc_by_data(
        self, file_uri: str | Path | None, data: bytes, *, metadata_text: str = "", doc_type: str = "txt",
    ) -> dict:
        return self._put_document(lambda uid: self.store.init_record_from_data(
            file_uri, uid, data, metadata_text=metadata_text, doc_type=doc_type,
        ))

    def attach_doc_chunk(self, document_id: int, data: bytes, *, metadata_text: str = "") -> dict:
        record_id = self._reserve_id()
        with self.store.write_scope():
            parent, chunk = self.store.attach_chunk(document_id, record_id, data, metadata_text=metadata_text)
            self._index_record(record_id, chunk, parent)
        return {"unique_id": record_id}

    def delete_records(self, record_ids: IdSelection) -> tuple[int, int, list[int]]:
        requested_ids = expand_ids(record_ids)
        with self.store.write_scope(exclusive=True):
            deleted_storage, missing_storage = self.store.delete_records(requested_ids)
            keys = [key for uid in requested_ids for key in (uid, str(uid))]
            with self._access() as access, access.transaction():
                deleted_db, missing_db = access.delete_records(keys)

        missing_db_keys = set(missing_db)
        missing = [uid for uid in missing_storage if uid in missing_db_keys and str(uid) in missing_db_keys]
        return deleted_db, deleted_storage, missing

    @staticmethod
    def _children(records: dict[int, RecordSchema]) -> dict[int, list[int]]:
        children = defaultdict(list)
        for record_id, record in sorted(records.items()):
            if record.parent_id:
                children[record.parent_id].append(record_id)
        return children

    @staticmethod
    def _document_info(record: RecordSchema, chunks: list[int]) -> dict[str, object]:
        return {
            "file_uri": record.metadata.get("file_uri", record.filepath),
            "type": record.metadata.get("doc_type", record.mime_type),
            "chunks": chunks,
        }

    def get_document_info(self, doc_ids: IdSelection) -> dict[str, object]:
        requested_ids = expand_ids(doc_ids)
        stored = self.store.get_all_records()
        children = self._children(stored)
        with self._access() as access:
            indexed = {
                entry.id: entry for entry in access.get_records(requested_ids)
                if isinstance(entry, FileEntry) and self._owns_file(entry)
            }
            db_only = [
                uid for uid in indexed
                if uid not in stored or stored[uid].parent_id
            ]
            indexed_children = defaultdict(list)
            for entry in access.get_document_chunks(db_only):
                if entry.chunk_id.isascii() and entry.chunk_id.isdecimal():
                    indexed_children[entry.parent_id].append(int(entry.chunk_id))

        found, inconsistent, not_found = [], [], []
        result = {"found": found, "inconsistent": inconsistent, "not_found": not_found}
        for uid in requested_ids:
            record = stored.get(uid)
            file = indexed.get(uid)
            if record is not None and record.parent_id == 0:
                info = self._document_info(record, children[uid])
                if file is not None:
                    found.append(uid)
                    result[str(uid)] = {"error_code": 0, "status": "success", "info": info}
                else:
                    inconsistent.append(uid)
                    result[str(uid)] = {
                        "error_code": 1, "status": "Not found in the doc storage: database", "info": info,
                    }
            elif file is not None:
                inconsistent.append(uid)
                result[str(uid)] = {
                    "error_code": 1,
                    "status": "Not found in the doc storage: file storage",
                    "info": {
                        "file_uri": file.filepath, "type": file.mime_type,
                        "chunks": sorted(indexed_children[uid]),
                    },
                }
            else:
                not_found.append(uid)
                result[str(uid)] = {"error_code": -1, "status": "The doc is absent or ID is incorrect"}
        return result

    def get_documents(self, offset: int = 0, limit: int = -1) -> dict[str, object]:
        if offset < 0:
            raise ValueError(f"offset must be greater than or equal to 0, got: {offset}")
        if limit < -1:
            raise ValueError(f"limit must be -1 or greater, got: {limit}")

        stored = self.store.get_all_records()
        children = self._children(stored)
        document_ids = sorted(uid for uid, record in stored.items() if record.parent_id == 0)
        page = document_ids[offset:] if limit == -1 else document_ids[offset:offset + limit]
        return {
            "offset": offset,
            "limit": len(page),
            "remaining": max(0, len(document_ids) - offset - len(page)),
            "docs": [{"id": uid, **self._document_info(stored[uid], children[uid])} for uid in page],
        }

    def read_ids(self, record_ids: IdSelection) -> dict[int, dict[str, object]]:
        requested_ids = expand_ids(record_ids)
        records = self.store.get_records(requested_ids)
        parent_ids = {record.parent_id for record in records.values() if record.parent_id}
        parents = {uid: record for uid, record in records.items() if record.parent_id == 0}
        parents.update(self.store.get_records(parent_ids - parents.keys()))
        payloads = {}
        payload_errors = {}
        document_ids = {record.parent_id or uid for uid, record in records.items()}
        for uid in document_ids:
            parent = parents.get(uid)
            if parent is None or parent.parent_id:
                payload_errors[uid] = f"Parent document id={uid} does not exist in file storage"
                continue
            try:
                payloads[uid] = self.store.read_record_data(parent)
            except OSError as error:
                payload_errors[uid] = f"Cannot read parent document id={uid} from file storage: {error}"

        results = {}
        for uid in requested_ids:
            record = records.get(uid)
            if record is None:
                results[uid] = self._read_error(uid, f"Record id={uid} does not exist")
                continue
            document_id = record.parent_id or uid
            if document_id in payload_errors:
                results[uid] = self._read_error(uid, payload_errors[document_id])
                continue
            payload = payloads[document_id]
            try:
                if record.parent_id:
                    payload = self._read_roi(uid, record.roi, payload)
                context = payload.decode("utf-8")
            except UnicodeDecodeError as error:
                results[uid] = self._read_error(uid, f"Record id={uid} does not contain valid UTF-8 text: {error}")
                continue
            except ValueError as error:
                results[uid] = self._read_error(uid, str(error))
                continue
            results[uid] = {
                "id": uid,
                "parent_id": document_id,
                "record_type": "chunk" if record.parent_id else "document",
                "context": context,
                "error_code": 0,
                "status": "success",
            }
        return results

    @staticmethod
    def _read_roi(record_id: int, roi: dict, payload: bytes) -> bytes:
        offset, size = roi.get("offset"), roi.get("size")
        if (
            roi.get("type") != "byte_range" or not isinstance(offset, int)
            or not isinstance(size, int) or offset < 0 or size < 0
        ):
            raise ValueError(f"Chunk id={record_id} has an invalid byte range")
        end = offset + size
        if end > len(payload):
            raise ValueError(f"Chunk id={record_id} range [{offset}, {end}) exceeds parent document size {len(payload)}")
        return payload[offset:end]

    def _owns_file(self, file: FileEntry) -> bool:
        # The store owns its numeric directories; other index users can live under the same prefix.
        return Path(file.filepath).parent == self.store.directory / str(file.id)

    def synchronize(self) -> dict:
        with self.store.write_scope(exclusive=True):
            stored = self.store.get_all_records()
            files = {uid: FileEntry.from_record(uid, rec) for uid, rec in stored.items() if rec.parent_id == 0}
            entries: dict[IndexId, IndexEntry] = dict(files)
            for uid, record in stored.items():
                if record.parent_id and record.parent_id in files:
                    chunk = ChunkEntry.from_record(uid, record)
                    entries[chunk.chunk_id] = chunk

            prefix = str(self.store.directory).rstrip("/") + "/"
            with self._access() as access, access.transaction():
                if stored:
                    access.advance_record_ids(max(stored))
                indexed = access.get_all_records(filepath_prefix=prefix)
                indexed_files = {
                    entry.id: entry for entry in indexed
                    if isinstance(entry, FileEntry) and self._owns_file(entry)
                }
                previous: dict[IndexId, IndexEntry] = dict(indexed_files)
                for entry in indexed:
                    if (
                        isinstance(entry, ChunkEntry) and entry.parent_id in indexed_files
                        and entry.chunk_id.isascii() and entry.chunk_id.isdecimal()
                    ):
                        previous[entry.chunk_id] = entry

                created = access.create_records_by_ids({uid: entry for uid, entry in entries.items() if uid not in previous})
                updated = access.update_records_by_ids({
                    uid: entry for uid, entry in entries.items()
                    if uid in previous and previous[uid] != entry
                })
                deleted, _ = access.delete_records(previous.keys() - entries.keys())

        return {
            "created": created,
            "updated": updated,
            "not_changed": len(entries) - created - updated,
            "deleted": deleted,
            "initial DB records": len(previous),
            "storage size": len(stored),
        }

    @staticmethod
    def _read_error(record_id: int, error_msg: str) -> dict[str, object]:
        return {"id": record_id, "error_code": -1, "status": "error", "error_msg": error_msg}
