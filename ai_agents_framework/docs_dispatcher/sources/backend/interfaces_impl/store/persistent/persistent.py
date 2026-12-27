from id_ranges import IdSelection, expand_ids

from contextlib import contextmanager
from hashlib import file_digest, sha256
from pathlib import Path
import shutil
from tempfile import NamedTemporaryFile
from typing import Iterable

from interfaces import RuntimeConfig
from interfaces.schema import RecordSchema
from interfaces.store import StorageRecordEntryInterface


class PersistentStorageRecordEntry(StorageRecordEntryInterface):
    """Own the naming, creation, reading and sizing of stored document data."""

    payload = "payload.storage_bin"

    def __init__(self, directory: Path):
        self.directory = Path(directory)

    def exists(self) -> bool:
        return self.directory.is_dir()

    def ensure_root(self) -> None:
        self.directory.mkdir(mode=0o777, parents=True, exist_ok=True)

    def create(self) -> None:
        self.directory.mkdir(mode=0o777, parents=True, exist_ok=False)

    def write_fields(self, **fields) -> None:
        self.require_directory()
        for name, value in fields.items():
            path = self.directory / getattr(self, name)
            path.write_text(str(value), encoding="utf-8")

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

    def init_record_from_path(self, file_uri: str | Path, unique_id: int, *,
                              logical_file_uri: str | Path | None = None,
                              parent_id: int = 0, offset: int = 0, metadata_text: str = "", doc_type: str = "", preserveOriginal: int = 1) -> RecordSchema:
        if not self.exists():
            raise RuntimeError(f"Cannot add the main document: {file_uri}, the storage path doesn't exist: {self.directory}")
        entry = self._entry(unique_id)
        entry.create()
        stored_file_uri = file_uri if logical_file_uri is None else logical_file_uri
        try:
            entry.copy_document(file_uri, preserveOriginal=preserveOriginal)
            size = entry.document_size()
            entry.write_fields(file_uri=stored_file_uri, offset=offset, size=size, parent_id=parent_id,
                               metadata=metadata_text, doc_type=doc_type)
        except Exception as error:
            entry._cleanup_incomplete_entry(error)
            raise

        return RecordSchema(file_uri=stored_file_uri, id=unique_id, offset=offset, size=size,
                             parent_id=parent_id, metadata={"comment": metadata_text} if metadata_text else {},
                             doc_type=doc_type)


    def init_record_from_data(self, file_uri: str | Path | None, unique_id: int, data: bytes, *,
                              parent_id: int = 0,
                              offset: int = 0, metadata_text: str = "", doc_type: str = "") -> RecordSchema:
        if not self.exists():
            raise RuntimeError(f"Cannot add the main document: {file_uri}, the storage path doesn't exist: {self.directory}")
        entry = self._entry(unique_id)
        entry.create()
        try:
            size = len(data)
            payload = data if parent_id == unique_id else b""
            entry.write_document(payload)
            entry.write_fields(file_uri=file_uri, offset=offset, size=size, parent_id=parent_id,
                               metadata=metadata_text, doc_type=doc_type)
        except Exception as error:
            entry._cleanup_incomplete_entry(error)
            raise

        return RecordSchema(file_uri=file_uri, id=unique_id, offset=offset, size=size,
                             parent_id=parent_id, metadata={"comment": metadata_text} if metadata_text else {},
                             doc_type=doc_type)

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
            # Parent records do not contain their child IDs, so scan every
            # numeric record directory and delete chunks of removed parents.
            for directory in self.directory.iterdir():
                if not directory.is_dir() or not directory.name.isdigit():
                    continue

                record_id = int(directory.name)
                # Do not retry requested records that failed to delete.
                if record_id in requested_id_set:
                    continue

                entry = type(self)(directory)
                record = RecordSchema(**entry.read_fields())
                if record.parent_id not in deleted_parent_ids:
                    continue

                try:
                    deleted = entry.delete()
                except OSError:
                    deleted = False

                if deleted:
                    deleted_count += 1
                else:
                    non_deleted_ids.append(record_id)

        return deleted_count, non_deleted_ids


    def get_records(self, record_ids: IdSelection) -> list[RecordSchema]:
        entries = [self._entry(unique_id) for unique_id in expand_ids(record_ids) ]
        return [RecordSchema(**entry.read_fields()) for entry in entries  if entry.exists()]

    def get_all_records(self) -> dict[int, RecordSchema]:
        records = {}
        for directory in self.directories(self.directory):
            if not directory.name.isascii() or not directory.name.isdecimal():
                continue
            record = RecordSchema(**type(self)(directory).read_fields())
            records[record.id] = record
        return records

    def chunk_locations(self, record_ids: Iterable[int] | None = None) -> dict[int, tuple[int, int]]:
        """Resolve numeric API handles to file IDs and chunk positions."""
        directory = self.directory / ".chunk-ids"
        paths = directory.glob("*") if record_ids is None else (directory / str(uid) for uid in record_ids)
        locations = {}
        for path in paths:
            if not path.name.isascii() or not path.name.isdecimal():
                continue
            try:
                parent_id, chunk_index = map(int, path.read_text(encoding="ascii").split())
            except FileNotFoundError:
                continue
            locations[int(path.name)] = (parent_id, chunk_index)
        return locations

    def save_chunk_location(self, record_id: int, parent_id: int, chunk_index: int) -> None:
        directory = self.directory / ".chunk-ids"
        directory.mkdir(exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="ascii", dir=directory, delete=False) as pending:
            temporary = Path(pending.name)
            try:
                pending.write(f"{parent_id} {chunk_index}\n")
                pending.close()
                temporary.replace(directory / str(record_id))
            finally:
                temporary.unlink(missing_ok=True)

    def delete_chunk_locations(self, record_ids: Iterable[int]) -> None:
        directory = self.directory / ".chunk-ids"
        for uid in record_ids:
            (directory / str(uid)).unlink(missing_ok=True)

    def _get_chunk_ids(self, document_ids: Iterable[int]) -> dict[int, list[int]]:
        requested_ids = _unique_ids(document_ids)
        chunk_ids_by_document = {document_id: [] for document_id in requested_ids}
        if not requested_ids:
            return chunk_ids_by_document

        requested_id_set = set(requested_ids)
        for directory in self.directory.iterdir():
            if not directory.is_dir() or not directory.name.isdigit():
                continue

            parent_id_path = directory / self.parent_id
            if not parent_id_path.is_file():
                continue

            record_id = int(directory.name)
            parent_id = int(parent_id_path.read_text(encoding="utf-8").strip())
            if parent_id in requested_id_set and record_id != parent_id:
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
        else:
            # shutil.move uses rename where possible and handles cross-mount uploads.
            shutil.move(str(file_uri), str(self.document_path()))

    def document_size(self) -> int:
        return self.document_path().stat().st_size

    def read_fields(self) -> dict:
        fields = {
            "id": int(self.directory.name),
            "file_uri": (self.directory / self.file_uri).read_text(encoding="utf-8"),
        }
        for name, filename in (
            ("parent_id", self.parent_id),
            ("offset", self.offset),
            ("size", self.size),
            ("metadata", self.metadata),
            ("doc_type", self.doc_type),
        ):
            path = self.directory / filename
            if not path.exists():
                continue
            value = path.read_text()
            if name in ("parent_id", "offset", "size"):
                value = int(value.strip())
            elif name == "metadata":
                value = {"comment": value} if value else {}
            fields[name] = value
        return fields


    def read_record_data(self, record: RecordSchema) -> bytes:
        entry = self._entry(record.id)
        return entry.document_path().read_bytes()

    def payload_path(self, record_id: int) -> Path:
        return self._entry(record_id).document_path()

    def hash_payload(
        self, record_id: int, chunks: Iterable[RecordSchema] = ()
    ) -> tuple[bytes, dict[int, bytes]]:
        chunk_hashes = {}
        with self.payload_path(record_id).open("rb") as payload:
            file_hash = file_digest(payload, "sha256").digest()
            payload_size = payload.seek(0, 2)
            for chunk in chunks:
                if chunk.offset < 0 or chunk.size < 0 or chunk.offset + chunk.size > payload_size:
                    raise ValueError(f"Chunk id={chunk.id} has an invalid byte range for document id={record_id}")
                payload.seek(chunk.offset)
                chunk_hash = sha256()
                remaining = chunk.size
                while remaining:
                    block = payload.read(min(remaining, 1024 * 1024))
                    if not block:
                        raise ValueError(f"Document id={record_id} was truncated while hashing chunk id={chunk.id}")
                    chunk_hash.update(block)
                    remaining -= len(block)
                chunk_hashes[chunk.id] = chunk_hash.digest()
        return file_hash, chunk_hashes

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
