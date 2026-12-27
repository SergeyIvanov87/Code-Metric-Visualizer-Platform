"""PostgreSQL access and persistent file-storage backend composition."""

from id_ranges import IdSelection, expand_ids

import base64
from contextlib import contextmanager
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from mimetypes import guess_type
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import unquote
from uuid import uuid4

from interfaces import Backend, RecordSchema, RuntimeConfig
from interfaces_impl.access.postgresql import PostgresqlAccessRecordEntry
from interfaces_impl.store.persistent import PersistentStorageRecordEntry
from interfaces.store.utils import prepare_doc_data
from interfaces.schema.index import ChunkEntry, FileEntry, IndexEntry, IndexId, chunk_identifier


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
            logical_file_uri = unquote(
                encoded_uri,
                encoding="utf-8",
                errors="strict",
            )
        except UnicodeDecodeError:
            continue
        if logical_file_uri:
            return logical_file_uri
    return file_uri


@dataclass(frozen=True)
class PostgresqlPersistentBackend(Backend):
    access: PostgresqlAccessRecordEntry
    store: PersistentStorageRecordEntry

    @classmethod
    @contextmanager
    def create_instance(cls, config: RuntimeConfig):
        with PersistentStorageRecordEntry.create_instance(config) as store:
            with PostgresqlAccessRecordEntry.create_instance(config) as access:
                yield cls(access=access, store=store)

    def _cleanup_failed_record(self, record: RecordSchema | None, original_error: Exception) -> None:
        if record is None:
            return
        try:
            self.store.delete_records([record.id], cascade_delete=False)
            if self.store.get_records([record.id]):
                raise RuntimeError(f"record id={record.id} remains in file storage")
        except Exception as cleanup_error:
            raise RuntimeError(
                f"{original_error}; rollback of record id={record.id} failed: {cleanup_error}"
            ) from original_error

    def _filepath(self, document_id: int) -> str:
        return str(self.store.payload_path(document_id).absolute())

    def _filepath_prefix(self) -> str:
        return str(self.store.directory.absolute()).rstrip("/") + "/"

    def _file_entry(
        self, record: RecordSchema, file_hash: bytes, previous: FileEntry | None = None
    ) -> FileEntry:
        doc_type = record.doc_type.rsplit(",", 1)[-1]
        mime_type = (
            (doc_type if "/" in doc_type else guess_type(f"document.{doc_type}")[0])
            or guess_type(str(record.file_uri))[0]
            or "application/octet-stream"
        )
        generation = previous.generation_id if previous and previous.file_hash == file_hash else uuid4()
        return FileEntry(record.id, self._filepath(record.id), file_hash, generation, mime_type)

    @staticmethod
    def _chunk_entry(
        record: RecordSchema, file: FileEntry, index: int, chunk_hash: bytes
    ) -> ChunkEntry:
        return ChunkEntry(
            chunk_identifier(file.id, index, chunk_hash),
            file.id, index, file.generation_id, chunk_hash,
            {"type": "byte_range", "offset": record.offset, "size": record.size},
            record.metadata or {},
        )

    @staticmethod
    def _file_record(file: FileEntry, stored: RecordSchema | None = None) -> RecordSchema:
        if stored is not None and stored.parent_id == file.id:
            return stored
        return RecordSchema(file_uri=file.filepath, id=file.id, parent_id=file.id, doc_type=file.mime_type)

    def _indexed_records(
        self, ids: list[int], stored: dict[int, RecordSchema]
    ) -> tuple[dict[int, RecordSchema], dict[int, IndexId]]:
        locations = self.store.chunk_locations(ids)
        files = self.access.get_records(uid for uid in ids if uid not in locations)
        records, keys = {}, {}
        for file in files:
            if file.filepath == self._filepath(file.id):
                records[file.id] = self._file_record(file, stored.get(file.id))
                keys[file.id] = file.id

        chunks = {
            (chunk.parent_id, chunk.chunk_index): chunk
            for chunk in self.access.get_document_chunks(parent_id for parent_id, _ in locations.values())
        }
        for uid, location in locations.items():
            chunk = chunks.get(location)
            if chunk is not None and chunk.roi.get("type") == "byte_range":
                disk_record = stored.get(uid)
                records[uid] = RecordSchema(
                    id=uid, parent_id=chunk.parent_id, offset=chunk.roi["offset"], size=chunk.roi["size"],
                    file_uri=disk_record.file_uri if disk_record else self._filepath(chunk.parent_id),
                    metadata=chunk.metadata,
                )
                keys[uid] = chunk.chunk_id
        return records, keys

    def _indexed_chunk_ids(self, document_ids: Iterable[int]) -> dict[int, list[int]]:
        result = {uid: [] for uid in document_ids}
        active = {
            (chunk.parent_id, chunk.chunk_index)
            for chunk in self.access.get_document_chunks(result)
        }
        for uid, location in sorted(self.store.chunk_locations().items()):
            if location in active:
                result[location[0]].append(uid)
        return result

    def _put_document(self, write_to_storage: Callable[[int], RecordSchema]) -> dict:
        record = None
        try:
            with self.access.persistent_write():
                (uid,) = self.access.create_unique_ids()
                record = write_to_storage(uid)
                file_hash, _ = self.store.hash_payload(uid)
                self.access.create_records_by_ids({uid: self._file_entry(record, file_hash)})
        except Exception as error:
            self._cleanup_failed_record(record, error)
            raise
        return {"unique_id": uid}

    def put_doc_by_uri(self, file_uri: str | Path, metadata_text: str = "", doc_type: str = "txt", preserveOriginal: int = 1) -> dict:
        if file_uri is None:
            raise ValueError("file_uri is required when adding a document by URI")
        logical_file_uri = _logical_file_uri(file_uri, metadata_text)
        return self._put_document(lambda uid: self.store.init_record_from_path(
            file_uri, uid, logical_file_uri=logical_file_uri, parent_id=uid, offset=0,
            metadata_text=metadata_text, doc_type=doc_type, preserveOriginal=preserveOriginal,
        ))

    def put_doc_by_data(self, file_uri: str | Path | None, data: bytes, *, metadata_text: str = "", doc_type: str = "txt") -> dict:
        if "base64" in doc_type:
            data = base64.b64decode(data)
        data = prepare_doc_data(data)
        return self._put_document(lambda uid: self.store.init_record_from_data(
            file_uri, uid, data, parent_id=uid, offset=0, metadata_text=metadata_text, doc_type=doc_type,
        ))

    def attach_doc_chunk(self, document_id: int, data: bytes, *, metadata_text: str = "") -> dict:
        record = None
        try:
            with self.access.persistent_write():
                self.access.lock_documents([document_id])
                data, parent, offset, file = self._locate_chunk(document_id, data)
                used_indexes = [
                    index for parent_id, index in self.store.chunk_locations().values()
                    if parent_id == document_id
                ]
                used_indexes.extend(
                    chunk.chunk_index for chunk in self.access.get_document_chunks([document_id])
                )
                index = max(used_indexes, default=-1) + 1
                (uid,) = self.access.create_unique_ids()
                record = self.store.init_record_from_data(
                    parent.file_uri, uid, data, offset=offset, parent_id=document_id,
                    metadata_text=metadata_text,
                )
                chunk = self._chunk_entry(record, file, index, sha256(data).digest())
                self.access.create_records_by_ids({chunk.chunk_id: chunk})
                self.store.save_chunk_location(uid, document_id, index)
        except Exception as error:
            self._cleanup_failed_record(record, error)
            if record is not None:
                self.store.delete_chunk_locations([record.id])
            raise
        return {"unique_id": uid}

    def _locate_chunk(
        self, document_id: int, data: bytes
    ) -> tuple[bytes, RecordSchema, int, FileEntry]:
        files = self.access.get_records([document_id])
        if not files or files[0].filepath != self._filepath(document_id):
            if self.store.chunk_locations([document_id]):
                raise ValueError(f"Record id={document_id} is not a full document")
            raise ValueError(f"Parent document id={document_id} does not exist in DB")
        file = files[0]

        stored_records = self.store.get_records([document_id])
        if not stored_records:
            raise ValueError(f"Parent document id={document_id} does not exist on a persistent storage")
        stored_parent = stored_records[0]
        if stored_parent.parent_id != stored_parent.id:
            raise ValueError(f"Storage record id={document_id} is not a full document")

        data = prepare_doc_data(data)
        if "base64" in stored_parent.doc_type.split(','):
            data = base64.b64decode(data)

        offset = self.store.read_record_data(stored_parent).find(data)
        if offset < 0:
            raise ValueError(
                f"chunk does not belong to the parent document by ID: "
                f"{document_id}, the chunk content cannot be found"
            )
        size = len(data)
        if stored_parent.size >= 0 and offset + size > stored_parent.size:
            raise ValueError(f"chunk with offset: {offset} and size: {size} does not fit into the parent document of size: {stored_parent.size}, type: {stored_parent.doc_type}")
        return data, stored_parent, offset, file

    def delete_records(self, record_ids: IdSelection) -> tuple[int, int, list[int]]:
        requested_ids = expand_ids(record_ids)
        with self.access.persistent_write():
            self.access.lock_documents(requested_ids)
            stored = {record.id: record for record in self.store.get_records(requested_ids)}
            indexed, keys = self._indexed_records(requested_ids, stored)
            missing_ids = [uid for uid in requested_ids if uid not in stored and uid not in indexed]
            parents = {
                uid for records in (stored, indexed) for uid, record in records.items()
                if record.parent_id == uid
            }
            removed_locations = set(requested_ids)
            removed_locations.update(
                uid for uid, (parent_id, _) in self.store.chunk_locations().items() if parent_id in parents
            )

            store_deleted_count, store_non_deleted_ids = self.store.delete_records(requested_ids, True)
            failed_storage_ids = [
                record.id for record in self.store.get_records(store_non_deleted_ids)
            ]
            if failed_storage_ids:
                raise RuntimeError(f"Could not delete file storage records: {failed_storage_ids}")

            access_deleted_count, _ = self.access.delete_records(keys.values())
            surviving, _ = self._indexed_records(requested_ids, {})
            if surviving:
                raise RuntimeError(f"Could not delete database records: {list(surviving)}")
        # A failed SQL delete leaves the numeric handles available for retry.
        self.store.delete_chunk_locations(removed_locations)
        return access_deleted_count, store_deleted_count, missing_ids

    def get_document_info(self, doc_ids: IdSelection) -> dict[str, object]:
        unique_doc_ids = expand_ids(doc_ids)
        store_records_by_id = {
            int(record.id): record
            for record in self.store.get_records(unique_doc_ids)
        }
        access_records_by_id, _ = self._indexed_records(unique_doc_ids, store_records_by_id)
        access_chunk_ids = self._indexed_chunk_ids(unique_doc_ids)
        store_chunk_ids = self.store._get_chunk_ids(unique_doc_ids)

        found: list[int] = []
        inconsistent: list[int] = []
        not_found: list[int] = []
        result: dict[str, object] = {
            "found": found,
            "inconsistent": inconsistent,
            "not_found": not_found,
        }

        for uid in unique_doc_ids:
            access_record = access_records_by_id.get(uid)
            store_record = store_records_by_id.get(uid)
            in_access = (
                access_record is not None
                and int(access_record.parent_id) == uid
            )
            in_store = (
                store_record is not None
                and int(store_record.parent_id) == uid
            )

            if in_access and in_store:
                found.append(uid)
                result[str(uid)] = {
                    "error_code": 0,
                    "status": "success",
                    "info": {
                        "file_uri": str(access_record.file_uri),
                        "type": access_record.doc_type,
                        "chunks": access_chunk_ids[uid],
                    },
                }
                continue

            if in_access:
                inconsistent.append(uid)
                result[str(uid)] = {
                    "error_code": 1,
                    "status": "Not found in the doc storage: file storage",
                    "info": {
                        "file_uri": str(access_record.file_uri),
                        "type": access_record.doc_type,
                        "chunks": access_chunk_ids[uid],
                    },
                }
            elif in_store:
                inconsistent.append(uid)
                result[str(uid)] = {
                    "error_code": 1,
                    "status": "Not found in the doc storage: database",
                    "info": {
                        "file_uri": str(store_record.file_uri),
                        "type": store_record.doc_type,
                        "chunks": store_chunk_ids[uid],
                    },
                }
            else:
                not_found.append(uid)
                result[str(uid)] = {
                    "error_code": -1,
                    "status": "The doc is absent or ID is incorrect",
                }

        return result

    def get_documents(self, offset: int = 0, limit: int = -1) -> dict[str, object]:
        if offset < 0:
            raise ValueError(f"offset must be greater than or equal to 0, got: {offset}")
        if limit < -1:
            raise ValueError(f"limit must be -1 or greater, got: {limit}")

        total_documents, file_rows = self.access.document_page(
            offset, limit, filepath_prefix=self._filepath_prefix()
        )
        document_ids = [file.id for file in file_rows]
        stored = {record.id: record for record in self.store.get_records(document_ids)}
        chunk_ids_by_document = self._indexed_chunk_ids(document_ids)
        documents = []
        for file in file_rows:
            document = self._file_record(file, stored.get(file.id))
            documents.append({
                "id": document.id,
                "file_uri": str(document.file_uri),
                "type": document.doc_type,
                "chunks": chunk_ids_by_document[document.id],
            })
        returned_limit = len(documents)
        return {
            "offset": offset,
            "limit": returned_limit,
            "remaining": max(0, total_documents - offset - returned_limit),
            "docs": documents,
        }


    def read_ids(self, record_ids: IdSelection) -> dict[int, dict[str, object]]:
        requested_ids = expand_ids(record_ids)
        store_records_by_id = {
            int(record.id): record
            for record in self.store.get_records(requested_ids)
        }

        access_records_by_id, _ = self._indexed_records(requested_ids, store_records_by_id)

        resolved_records: dict[int, tuple[int, int, int]] = {}
        results: dict[int, dict[str, object]] = {}

        for record_id in requested_ids:
            access_record = access_records_by_id.get(record_id)
            store_record = store_records_by_id.get(record_id)

            if access_record is None and store_record is None:
                results[record_id] = self._read_error(
                    record_id,
                    f"Record id={record_id} does not exist",
                )
                continue

            if access_record is not None and store_record is not None:
                differences = access_record.get_difference(store_record)
                parent_id = int(access_record.parent_id)
                offset = int(access_record.offset)
                size = int(access_record.size)
                if "parent_id" in differences:
                    results[record_id] = self._read_error(
                        record_id,
                        f"Record id={record_id} has inconsistent parent_id "
                        "between DB and file storage",
                    )
                    continue
                if (
                    parent_id != record_id
                    and any(
                        field_name in differences
                        for field_name in ("offset", "size")
                    )
                ):
                    results[record_id] = self._read_error(
                        record_id,
                        f"Chunk id={record_id} has inconsistent offset or size "
                        "between DB and file storage",
                    )
                    continue
                resolved_records[record_id] = (parent_id, offset, size)
                continue

            record = access_record if access_record is not None else store_record
            resolved_records[record_id] = (
                int(record.parent_id),
                int(record.offset),
                int(record.size),
            )

        document_ids = self._unique_ids(
            record_id if parent_id == record_id else parent_id
            for record_id, (parent_id, _, _) in resolved_records.items()
        )
        missing_document_ids = [
            document_id
            for document_id in document_ids
            if document_id not in store_records_by_id
        ]
        store_records_by_id.update(
            {
                int(record.id): record
                for record in self.store.get_records(missing_document_ids)
            }
        )

        payloads: dict[int, bytes] = {}
        payload_errors: dict[int, str] = {}
        for document_id in document_ids:
            document = store_records_by_id.get(document_id)
            if document is None:
                payload_errors[document_id] = (
                    f"Parent document id={document_id} does not exist in file storage"
                )
                continue
            if int(document.parent_id) != int(document.id):
                payload_errors[document_id] = (
                    f"Parent id={document_id} does not identify a full document "
                    "in file storage"
                )
                continue

            try:
                payloads[document_id] = self.store.read_record_data(document)
            except OSError as exc:
                payload_errors[document_id] = (
                    f"Cannot read parent document id={document_id} "
                    f"from file storage: {exc}"
                )

        for record_id, (parent_id, offset, size) in resolved_records.items():
            record_type = "document" if parent_id == record_id else "chunk"
            document_id = record_id if record_type == "document" else parent_id
            payload_error = payload_errors.get(document_id)
            if payload_error is not None:
                results[record_id] = self._read_error(record_id, payload_error)
                continue

            document_data = payloads[document_id]
            if record_type == "document":
                context_data = document_data
            else:
                if offset < 0 or size < 0:
                    results[record_id] = self._read_error(
                        record_id,
                        f"Chunk id={record_id} has invalid offset={offset} or size={size}",
                    )
                    continue
                chunk_end = offset + size
                if chunk_end > len(document_data):
                    results[record_id] = self._read_error(
                        record_id,
                        f"Chunk id={record_id} range [{offset}, {chunk_end}) "
                        f"exceeds parent document size {len(document_data)}",
                    )
                    continue
                context_data = document_data[offset:chunk_end]

            try:
                context = context_data.decode("utf-8")
            except UnicodeDecodeError as exc:
                results[record_id] = self._read_error(
                    record_id,
                    f"Record id={record_id} does not contain valid UTF-8 text: {exc}",
                )
                continue

            results[record_id] = {
                "id": record_id,
                "parent_id": parent_id,
                "record_type": record_type,
                "context": context,
                "error_code": 0,
                "status": "success",
            }

        return {record_id: results[record_id] for record_id in requested_ids}

    def synchronize(self) -> dict:
        self.store.ensure_root()
        with self.access.persistent_write(reconcile=True):
            stored = self.store.get_all_records()
            indexed = self.access.get_all_records(filepath_prefix=self._filepath_prefix())
            files = {
                entry.id: entry for entry in indexed
                if isinstance(entry, FileEntry) and entry.filepath == self._filepath(entry.id)
            }
            indexed_chunks = [
                entry for entry in indexed if isinstance(entry, ChunkEntry) and entry.parent_id in files
            ]
            chunks = {
                (entry.parent_id, entry.chunk_index): entry
                for entry in indexed_chunks if entry.generation_id == files[entry.parent_id].generation_id
            }
            obsolete = set(files) | {chunk.chunk_id for chunk in indexed_chunks}
            documents = {uid: record for uid, record in stored.items() if record.parent_id == uid}
            chunks_by_parent = defaultdict(list)
            for uid, record in sorted(stored.items()):
                if record.parent_id != uid and record.parent_id in documents:
                    chunks_by_parent[record.parent_id].append(record)

            locations = self.store.chunk_locations()
            next_index = defaultdict(int)
            for parent_id, index in set(locations.values()) | set(chunks):
                next_index[parent_id] = max(next_index[parent_id], index + 1)

            counts = dict(created=0, updated=0, not_changed=0)
            live_handles = set()
            for doc_id, document in documents.items():
                children = chunks_by_parent[doc_id]
                file_hash, chunk_hashes = self.store.hash_payload(doc_id, children)
                file = self._file_entry(document, file_hash, files.get(doc_id))
                counts[self._reconcile_entry(doc_id, file, files.get(doc_id))] += 1
                obsolete.discard(doc_id)
                for child in children:
                    uid = child.id
                    location = locations.get(uid)
                    if location is None or location[0] != doc_id:
                        location = (doc_id, next_index[doc_id])
                        next_index[doc_id] += 1
                        self.store.save_chunk_location(uid, *location)
                    previous = chunks.get(location)
                    entry = self._chunk_entry(child, file, location[1], chunk_hashes[uid])
                    key = previous.chunk_id if previous else entry.chunk_id
                    counts[self._reconcile_entry(key, entry, previous)] += 1
                    obsolete.discard(key)
                    live_handles.add(uid)

            deleted, _ = self.access.delete_records(obsolete)
            if stored:
                self.access.advance_record_ids(max(stored))

        self.store.delete_chunk_locations(locations.keys() - live_handles)
        return {
            **counts,
            "deleted": deleted,
            "initial DB records": len(files) + len(indexed_chunks),
            "storage size": len(stored),
        }

    def _reconcile_entry(self, key: IndexId, entry: IndexEntry, previous: IndexEntry | None) -> str:
        if previous is None:
            self.access.create_records_by_ids({key: entry})
            return "created"
        if entry != previous:
            self.access.update_record_by_id(key, entry)
            return "updated"
        return "not_changed"

    @staticmethod
    def _read_error(record_id: int, error_msg: str) -> dict[str, object]:
        return {
            "id": record_id,
            "error_code": -1,
            "status": "error",
            "error_msg": error_msg,
        }


    @staticmethod
    def _unique_ids(non_unique_ids: Iterable[int]) -> list[int]:
        return list(dict.fromkeys(non_unique_ids))
