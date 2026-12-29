"""Compose the selected access and persistent storage interfaces."""

from id_ranges import IdSelection, expand_ids

import base64
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
from urllib.parse import unquote

from interfaces import Backend, RuntimeConfig
from interfaces.access import AccessRecordEntryInterface
from interfaces.schema import RecordSchema, RegionOfInterest
from interfaces.store import StorageRecordEntryInterface
from interfaces_impl.access.postgresql import PostgresqlAccessRecordEntry
from interfaces_impl.store.persistent import PersistentStorageRecordEntry
from interfaces.store.utils import prepare_doc_data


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
    access: AccessRecordEntryInterface
    store: StorageRecordEntryInterface

    @classmethod
    @contextmanager
    def create_instance(cls, config: RuntimeConfig):
        with PersistentStorageRecordEntry.create_instance(config) as store:
            with PostgresqlAccessRecordEntry.create_instance(config) as access:
                yield cls(access=access, store=store)

    def _cleanup_failed_record(
        self,
        unique_id: int,
        original_error: Exception,
        *,
        cleanup_storage: bool,
    ) -> None:
        if not cleanup_storage:
            return

        try:
            _, non_deleted_ids = self.store.delete_records([unique_id], cascade_delete=False)
            # A non-deleted ID can be missing or can still need cleanup.
            if non_deleted_ids and self.store.get_records(non_deleted_ids):
                raise RuntimeError(f"record id={unique_id} remains in file storage")
        except Exception as rollback_error:
            raise RuntimeError(
                f"{original_error}; rollback of record id={unique_id} failed: {rollback_error}"
            ) from original_error


    def put_doc_by_uri(self, file_uri: str | Path, metadata_text: str = "", doc_type: str = "txt", preserveOriginal: int = 1) -> dict:
        if file_uri is None:
            raise ValueError("file_uri is required when adding a document by URI")
        logical_file_uri = _logical_file_uri(file_uri, metadata_text)

        count_of_docs_to_insert = 1
        unique_id_candidates = self.access.create_unique_ids(count_of_docs_to_insert)
        uid = next(iter(unique_id_candidates))

        stored_record = None
        try:
            stored_record = self.store.init_record_from_path(
                file_uri,
                uid,
                logical_file_uri=logical_file_uri,
                parent_id=uid,
                metadata_text=metadata_text,
                doc_type=doc_type,
                preserveOriginal=preserveOriginal,
            )
            if self.access.create_records_by_ids({uid: stored_record}) != 1:
                raise RuntimeError(f"Could not index stored record id={uid}")
        except Exception as error:
            self._cleanup_failed_record(
                uid,
                error,
                cleanup_storage=stored_record is not None,
            )
            raise

        return {"unique_id": uid}

    def put_doc_by_data(self, file_uri: str | Path | None, data: bytes, *, metadata_text: str = "", doc_type: str = "txt") -> dict:
        if "base64" in doc_type:
            data = base64.b64decode(data)
        data = prepare_doc_data(data)

        count_of_docs_to_insert = 1
        unique_id_candidates = self.access.create_unique_ids(count_of_docs_to_insert)
        uid = next(iter(unique_id_candidates))

        stored_record = None
        try:
            stored_record = self.store.init_record_from_data(
                file_uri,
                uid,
                data,
                parent_id=uid,
                metadata_text=metadata_text,
                doc_type=doc_type,
            )
            if self.access.create_records_by_ids({uid: stored_record}) != 1:
                raise RuntimeError(f"Could not index stored record id={uid}")
        except Exception as error:
            self._cleanup_failed_record(
                uid,
                error,
                cleanup_storage=stored_record is not None,
            )
            raise

        return {"unique_id": uid}


    def attach_doc_chunk(self, document_id: int, data: bytes, *, metadata_text: str = "") -> dict:
        parent_records = self.access.get_records([document_id])
        if len(parent_records) == 0:
            raise ValueError(f"Parent document id={document_id} does not exist in DB")
        if parent_records[0].parent_id != document_id:
            raise ValueError(f"Record id={document_id} is not a full document")

        stored_records = self.store.get_records([document_id])
        if len(stored_records) == 0:
            raise ValueError(f"Parent document id={document_id} does not exist on a persistent storage")
        stored_parent = stored_records[0]
        if stored_parent.parent_id != stored_parent.id:
            raise ValueError(f"Storage record id={document_id} is not a full document")

        data = prepare_doc_data(data)
        if "base64" in stored_parent.doc_type.split(','):
            data = base64.b64decode(data)

        # determine chunks offset and size
        parent_data = self.store.read_record_data(stored_parent)
        offset = parent_data.find(data)
        if offset < 0:
            raise ValueError(
                f"chunk does not belong to the parent document by ID: "
                f"{stored_parent.id}, the chunk content cannot be found"
            )
        roi = RegionOfInterest()
        roi.set_specific_roi(RegionOfInterest.BYTE_RANGE, offset=offset, size=len(data))

        count_of_docs_to_insert = 1
        unique_id_candidates = self.access.create_unique_ids(count_of_docs_to_insert)
        uid = next(iter(unique_id_candidates))

        stored_record_chunk = None
        try:
            stored_record_chunk = self.store.init_record_from_data(
                stored_parent.file_uri,
                uid,
                data,
                roi=roi,
                parent_id=stored_parent.id,
                metadata_text=metadata_text,
            )
            if self.access.create_records_by_ids({uid: stored_record_chunk}) != 1:
                raise RuntimeError(f"Could not index stored record id={uid}")
        except Exception as error:
            self._cleanup_failed_record(
                uid,
                error,
                cleanup_storage=stored_record_chunk is not None,
            )
            raise

        return {"unique_id": uid}


    def delete_records(self, record_ids: IdSelection) -> tuple[int, int, list[int]]:
        record_ids = expand_ids(record_ids)
        store_deleted_count, store_non_deleted_ids = self.store.delete_records(record_ids, True)
        failed_storage_ids = [
            int(record.id) for record in self.store.get_records(store_non_deleted_ids)
        ]
        if failed_storage_ids:
            # Keep SQL metadata and make the caller retain Chroma vectors when
            # an existing document or a cascaded chunk cannot be removed.
            raise RuntimeError(f"Could not delete file storage records: {failed_storage_ids}")

        access_deleted_count, access_non_deleted_ids = self.access.delete_records(record_ids, True)
        failed_access_ids = [
            int(record.id) for record in self.access.get_records(access_non_deleted_ids)
        ]
        if failed_access_ids:
            raise RuntimeError(f"Could not delete database records: {failed_access_ids}")
        missing_from_both = set(store_non_deleted_ids) & set(access_non_deleted_ids)
        missing_ids = [record_id for record_id in record_ids if record_id in missing_from_both]
        return access_deleted_count, store_deleted_count, missing_ids

    def get_document_info(self, doc_ids: IdSelection) -> dict[str, object]:
        unique_doc_ids = expand_ids(doc_ids)
        store_records = self.store.get_all_records()
        access_records_by_id = {
            record.id: record
            for record in self.access.get_records(unique_doc_ids)
        }
        missing_from_store = [
            uid for uid in unique_doc_ids
            if uid in access_records_by_id and uid not in store_records
        ]
        access_chunk_ids = self._get_chunk_ids(
            missing_from_store, self.access.get_all_records()
        ) if missing_from_store else {}
        store_chunk_ids = self._get_chunk_ids(unique_doc_ids, store_records.values())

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
            store_record = store_records.get(uid)
            in_access = (
                access_record is not None
                and int(access_record.parent_id) == uid
            )
            in_store = (
                store_record is not None
                and store_record.parent_id != 0
                and int(store_record.parent_id) == uid
            )

            if in_access and in_store:
                found.append(uid)
                result[str(uid)] = {
                    "error_code": 0,
                    "status": "success",
                    "info": {
                        "file_uri": str(store_record.file_uri),
                        "type": store_record.doc_type,
                        "chunks": store_chunk_ids[uid],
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
                        "chunks": access_chunk_ids.get(uid, []),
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

        total_documents, document_rows = self.access.document_page(offset, limit)
        document_ids = [document.id for document in document_rows]
        indexed_records = self.access.get_all_records() if document_ids else []
        chunk_ids_by_document = self._get_chunk_ids(document_ids, indexed_records)
        stored = {record.id: record for record in self.store.get_records(document_ids)}
        documents = []
        for indexed in document_rows:
            document = stored.get(indexed.id, indexed)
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
        access_records_by_id = {
            int(record.id): record
            for record in self.access.get_records(requested_ids)
        }
        store_records_by_id = {
            int(record.id): record
            for record in self.store.get_records(requested_ids)
        }

        resolved_records: dict[int, tuple[int, RegionOfInterest]] = {}
        results: dict[int, dict[str, object]] = {}

        for record_id in requested_ids:
            record = store_records_by_id.get(record_id)
            if record is None:
                results[record_id] = self._read_error(
                    record_id,
                    f"Record id={record_id} does not exist",
                )
                continue

            indexed_record = access_records_by_id.get(record_id)
            if indexed_record is not None:
                differences = indexed_record.get_difference(record)
                if "parent_id" in differences:
                    results[record_id] = self._read_error(
                        record_id,
                        f"Record id={record_id} has inconsistent parent_id between DB and file storage",
                    )
                    continue
                if record.parent_id != record_id and "roi" in differences:
                    results[record_id] = self._read_error(
                        record_id,
                        f"Chunk id={record_id} has inconsistent ROI between DB and file storage",
                    )
                    continue
            resolved_records[record_id] = (record.parent_id, record.roi)

        document_ids = self._unique_ids(
            record_id if parent_id == record_id else parent_id
            for record_id, (parent_id, _) in resolved_records.items()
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

        for record_id, (parent_id, roi) in resolved_records.items():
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
                try:
                    offset, size = roi.get_specific_roi(RegionOfInterest.BYTE_RANGE)
                except ValueError as error:
                    results[record_id] = self._read_error(
                        record_id,
                        f"Chunk id={record_id} has an invalid ROI: {error}",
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
        access_records = [
            record for record in self.access.get_all_records()
            if self._record_belongs_to_store(record)
        ]
        storage_records = self.store.get_all_records()
        documents = {
            uid for uid, record in storage_records.items() if record.parent_id and record.parent_id == uid
        }
        indexable_records = {
            uid: record for uid, record in storage_records.items() if record.parent_id in documents
        }
        remaining_storage_records = dict(indexable_records)

        record_ids_to_delete: list[int] = []
        records_to_update = {}

        for access_record in access_records:
            record_id = int(access_record.id)
            storage_record = remaining_storage_records.pop(record_id, None)
            if storage_record is None:
                record_ids_to_delete.append(record_id)
                continue

            differences = access_record.get_difference(storage_record)
            if differences.keys() & storage_record.get_indexed_fields():
                records_to_update[record_id] = storage_record

        deleted, _ = self.access.delete_records(
            record_ids_to_delete,
            cascade_delete=False,
        )
        updated = self.access.update_records_by_ids(records_to_update)
        created = self.access.create_records_by_ids(remaining_storage_records)

        return {
            "created": created,
            "updated": updated,
            "deleted": deleted,
            "not_changed": len(indexable_records) - updated - created,
            "initial DB records": len(access_records),
            "storage size": len(storage_records),
        }

    def _record_belongs_to_store(self, record: RecordSchema) -> bool:
        record_directory = Path(record.filepath).parent
        return record.id is not None and record_directory.parent == self.store.directory.absolute()

    @staticmethod
    def _get_chunk_ids(document_ids, records):
        chunk_ids_by_document = {uid: [] for uid in document_ids}
        for record in records:
            if (
                record.id is not None and record.parent_id != 0
                and record.parent_id in chunk_ids_by_document and record.parent_id != record.id
            ):
                chunk_ids_by_document[record.parent_id].append(record.id)
        for chunk_ids in chunk_ids_by_document.values():
            chunk_ids.sort()
        return chunk_ids_by_document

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
