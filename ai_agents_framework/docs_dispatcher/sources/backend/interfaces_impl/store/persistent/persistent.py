from id_ranges import IdSelection, expand_ids

from contextlib import contextmanager
from hashlib import file_digest, sha256
import json
from mimetypes import guess_type
import os
from pathlib import Path
import shutil
from typing import Iterable
from uuid import UUID, uuid4

from interfaces import RuntimeConfig
from interfaces.schema import RecordSchema, RegionOfInterest
from interfaces.store import StorageRecordEntryInterface


class PersistentStorageRecordEntry(StorageRecordEntryInterface):
    """Own the naming, creation, reading and sizing of stored document data."""

    payload = "payload.storage_bin"
    record_file = "record.json"
    record_ext_file = "record_ext.json"

    def __init__(self, directory: Path):
        self.directory = Path(directory)

    def exists(self) -> bool:
        return self.directory.is_dir()

    def ensure_root(self) -> None:
        self.directory.mkdir(mode=0o777, parents=True, exist_ok=True)

    def create(self) -> None:
        self.directory.mkdir(mode=0o777, parents=True, exist_ok=False)

    def write_fields(self, record: RecordSchema) -> None:
        self.require_directory()
        fields, ext = record.to_json_fields()
        self._write_json(self.directory / self.record_ext_file, ext)
        self._publish_record_file(fields)

    def _publish_record_file(self, fields: dict) -> None:
        pending = self.directory / f".{self.record_file}.tmp"
        self._write_json(pending, fields)
        pending.replace(self.directory / self.record_file)

    @staticmethod
    def _write_json(path: Path, fields: dict) -> None:
        with path.open("w", encoding="utf-8") as output:
            output.write(json.dumps(fields, ensure_ascii=False))
            output.flush()
            os.fsync(output.fileno())

    def _sync_directory(self) -> None:
        descriptor = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def require_directory(self) -> None:
        assert self.exists(), (
            "A storage record must describe a valid directory: "
            f"{self.directory}"
        )

    def delete(self) -> bool:
        if not self.directory.exists():
            return False
        shutil.rmtree(self.directory)
        return True

    def _cleanup_incomplete_entry(self, original_error: Exception) -> None:
        try:
            self.delete()
        except OSError as cleanup_error:
            raise RuntimeError(
                f"{original_error}; cleanup of incomplete storage entry "
                f"{self.directory} failed: {cleanup_error}"
            ) from original_error

    @contextmanager
    def _create_record(self, unique_id: int, parent_id: int):
        entry = self._entry(unique_id)
        if entry.directory.exists() or entry.directory.is_symlink():
            raise FileExistsError(f"Storage record already exists: {entry.directory}")
        pending = type(self)(self.directory / f".record-{unique_id}-{uuid4().hex}")
        pending.create()
        cleanup_entry = pending
        try:
            yield pending, entry
            if not RecordSchema.is_chunk(unique_id, parent_id):
                payload_path = pending.document_path()
                if not payload_path.is_file() or payload_path.is_symlink():
                    raise OSError(f"Storage record id={unique_id} is missing a regular payload file")
                with payload_path.open("rb") as payload:
                    os.fsync(payload.fileno())
            # The numeric directory becomes visible with all its files present.
            pending._sync_directory()
            pending.directory.rename(entry.directory)
            cleanup_entry = entry
            self._sync_directory()
        except Exception as error:
            cleanup_entry._cleanup_incomplete_entry(error)
            raise

    def init_record_from_path(self, file_uri: str | Path, unique_id: int, *,
                              logical_file_uri: str | Path | None = None,
                              parent_id: int = 0, roi: RegionOfInterest | None = None, metadata_text: str = "", doc_type: str = "", preserveOriginal: int = 1) -> RecordSchema:
        if not self.exists():
            raise RuntimeError(f"Cannot add the main document: {file_uri}, the storage path doesn't exist: {self.directory}")
        source = Path(file_uri)
        is_chunk = RecordSchema.is_chunk(unique_id, parent_id)
        stored_file_uri = file_uri if logical_file_uri is None else logical_file_uri
        with self._create_record(unique_id, parent_id) as (pending, entry):
            if is_chunk:
                payload_path = source
            else:
                pending.copy_document(source, preserveOriginal=preserveOriginal)
                payload_path = pending.document_path()
            with payload_path.open("rb") as payload:
                file_hash = file_digest(payload, "sha256").digest()
            if is_chunk and preserveOriginal == 0:
                source.unlink()
            record = self._record(entry, unique_id, parent_id, roi, stored_file_uri, file_hash, metadata_text, doc_type)
            pending.write_fields(record)

        return record


    def init_record_from_data(self, file_uri: str | Path | None, unique_id: int, data: bytes, *,
                              parent_id: int = 0,
                              roi: RegionOfInterest | None = None, metadata_text: str = "", doc_type: str = "") -> RecordSchema:
        if not self.exists():
            raise RuntimeError(f"Cannot add the main document: {file_uri}, the storage path doesn't exist: {self.directory}")
        with self._create_record(unique_id, parent_id) as (pending, entry):
            if not RecordSchema.is_chunk(unique_id, parent_id):
                payload = data if parent_id == unique_id else b""
                if pending.write_document(payload) != len(payload):
                    raise OSError(f"Incomplete payload write for storage record id={unique_id}")
            record = self._record(entry, unique_id, parent_id, roi, file_uri, sha256(data).digest(), metadata_text, doc_type)
            pending.write_fields(record)

        return record

    def _record(self, entry, unique_id, parent_id, roi, file_uri, file_hash, metadata_text, doc_type):
        metadata = {"comment": metadata_text} if metadata_text else {}
        # A full document owns the URI and input type.
        if parent_id == unique_id:
            metadata.update(file_uri=str(file_uri), doc_type=doc_type)
        # A chunk inherits the generation and MIME type from its parent.
        if RecordSchema.is_chunk(unique_id, parent_id):
            parent = self._entry(parent_id).read_record_fields()
            generation_id = UUID(parent["generation_id"])
            mime_type = parent["mime_type"]
        # Full documents and orphans have no parent metadata to inherit.
        else:
            doc_types = doc_type.split(",")
            media = doc_types[-1]
            mime_type = (
                (media if "/" in media else guess_type(f"document.{media}")[0])
                or guess_type(str(file_uri))[0]
                or "application/octet-stream"
            )
            # The agent tags decoded text, including code, as txt even when the extension has no text MIME mapping.
            if "txt" in doc_types and not RegionOfInterest.supports_byte_range(mime_type):
                mime_type = "text/plain"
            generation_id = uuid4()
        return RecordSchema(
            filepath=str(entry.document_path().absolute()), hash=file_hash, generation_id=generation_id,
            mime_type=mime_type, parent_id=parent_id,
            roi=roi if roi is not None else RegionOfInterest(), metadata=metadata,
        )

    def delete_records(self, record_ids: IdSelection, cascade_delete: bool = True) -> tuple[int, list[int]]:
        requested_ids = expand_ids(record_ids)
        requested_id_set = set(requested_ids)
        records_by_id = {
            int(record.id): record
            for record in self.get_records(requested_ids)
        }
        non_deleted_ids = []
        deleted_parent_ids = set()
        deleted_count = 0

        for record_id in requested_ids:
            record = records_by_id.get(record_id)
            if record is None:
                non_deleted_ids.append(record_id)
                # Retrying after a partial deletion can leave children of an absent parent.
                if not self._entry(record_id).exists():
                    deleted_parent_ids.add(record_id)
                continue

            entry_to_delete = self._entry(record_id)
            try:
                deleted = entry_to_delete.delete()
            except OSError:
                deleted = False

            if not deleted:
                non_deleted_ids.append(record_id)
                continue

            deleted_count += 1
            if record.id == record.parent_id:
                deleted_parent_ids.add(int(record.id))

        if cascade_delete and deleted_parent_ids:
            children = self._get_chunk_ids(deleted_parent_ids)
            for record_id in sorted({uid for ids in children.values() for uid in ids} - requested_id_set):
                try:
                    deleted = self._entry(record_id).delete()
                except OSError:
                    deleted = False

                if deleted:
                    deleted_count += 1
                else:
                    non_deleted_ids.append(record_id)

        return deleted_count, non_deleted_ids


    def get_records(self, record_ids: IdSelection) -> list[RecordSchema]:
        records = []
        for unique_id in expand_ids(record_ids):
            entry = self._entry(unique_id)
            # The main file is published last, once the entry can be read.
            if not (entry.directory / self.record_file).is_file():
                continue
            try:
                record = entry.read_fields()
            except FileNotFoundError:
                if (entry.directory / self.record_file).exists():
                    raise
                continue
            records.append(record)
        return records

    def get_all_records(self) -> dict[int, RecordSchema]:
        if not self.exists():
            return {}
        record_ids = (
            int(directory.name) for directory in self.directories(self.directory)
            if RecordSchema.is_valid_record_name(directory.name)
        )
        return {record.id: record for record in self.get_records(record_ids)}

    def _get_chunk_ids(self, document_ids: Iterable[int]) -> dict[int, list[int]]:
        requested_ids = _unique_ids(document_ids)
        chunk_ids_by_document = {document_id: [] for document_id in requested_ids}
        if not requested_ids or not self.exists():
            return chunk_ids_by_document

        requested_id_set = set(requested_ids)
        for directory in self.directory.iterdir():
            if not directory.is_dir() or not RecordSchema.is_valid_record_name(directory.name):
                continue
            if not (directory / self.record_file).is_file():
                continue
            entry = type(self)(directory)
            try:
                # Empty files can belong to empty documents or earlier chunk placeholders.
                if entry.document_path().stat().st_size > 0:
                    continue
            except FileNotFoundError:
                pass
            try:
                ext = entry.read_record_ext_fields()
            except FileNotFoundError:
                if (directory / self.record_file).exists():
                    raise
                continue
            record_id = int(directory.name)
            parent_id = ext["parent_id"]
            if parent_id in requested_id_set and RecordSchema.is_chunk(record_id, parent_id):
                chunk_ids_by_document[parent_id].append(record_id)

        for chunk_ids in chunk_ids_by_document.values():
            chunk_ids.sort()

        return chunk_ids_by_document


    def _entry(self, unique_id: int):
        return type(self)(self.record_path(self.directory, unique_id))

    @staticmethod
    def record_path(storage_uri: Path, unique_id: int) -> Path:
        return storage_uri / str(unique_id)

    def copy_document(self, file_uri: str | Path, preserveOriginal: int = 1) -> None:
        if preserveOriginal != 0:
            shutil.copyfile(file_uri, self.document_path())
        elif Path(file_uri).is_symlink():
            # Consume the source link while storing independent document bytes.
            shutil.copyfile(file_uri, self.document_path())
            Path(file_uri).unlink()
        else:
            # shutil.move uses rename where possible and handles cross-mount uploads.
            shutil.move(str(file_uri), str(self.document_path()))

    def read_record_fields(self) -> dict:
        return json.loads((self.directory / self.record_file).read_text(encoding="utf-8"))

    def read_record_ext_fields(self) -> dict:
        return json.loads((self.directory / self.record_ext_file).read_text(encoding="utf-8"))

    def read_fields(self) -> RecordSchema:
        return RecordSchema.create_from_json(
            self.read_record_fields(),
            self.read_record_ext_fields(),
            filepath=str(self.document_path().absolute()),
        )


    def read_record_data(self, record: RecordSchema) -> bytes:
        entry = self._entry(record.id)
        return entry.document_path().read_bytes()

    def document_path(self) -> Path:
        return self.directory / self.payload

    def write_document(self, data: bytes | bytearray) -> int:
        return self.document_path().write_bytes(data)

    @classmethod
    @contextmanager
    def create_instance(cls, config: RuntimeConfig):
        value = config.options.get("storage_uri")
        if not value:
            raise ValueError("Persistent storage requires storage_uri")
        yield cls(Path(value))

def _unique_ids(record_ids: IdSelection) -> list[int]:
    return list(dict.fromkeys(record_ids))
