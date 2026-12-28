"""Filesystem records and payloads for the persistent dispatcher."""

import base64
import json
import os
import shutil
from contextlib import contextmanager
from dataclasses import asdict
from fcntl import LOCK_EX, LOCK_SH, flock
from hashlib import file_digest, sha256
from mimetypes import guess_type
from pathlib import Path
from uuid import UUID, uuid4

from id_ranges import IdSelection, expand_ids

from interfaces import RuntimeConfig
from interfaces.schema import RecordSchema
from interfaces.store import StorageRecordEntryInterface
from interfaces.store.utils import prepare_doc_data


class PersistentStorageRecordEntry(StorageRecordEntryInterface):
    payload = "payload.storage_bin"
    record_file = "record.json"

    def __init__(self, directory: Path):
        self.directory = directory.absolute()

    def ensure_root(self) -> None:
        self.directory.mkdir(mode=0o777, parents=True, exist_ok=True)

    @contextmanager
    def write_scope(self, *, exclusive: bool = False):
        """Keep deletion and reconciliation out of concurrent record creation."""
        self.ensure_root()
        directory_fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            flock(directory_fd, LOCK_EX if exclusive else LOCK_SH)
            yield
        finally:
            os.close(directory_fd)

    def _record_path(self, record_id: int) -> Path:
        return self.directory / str(record_id)

    def _load_record(self, record_id: int) -> RecordSchema | None:
        try:
            contents = (self._record_path(record_id) / self.record_file).read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        values = json.loads(contents)
        values["hash"] = bytes.fromhex(values["hash"])
        values["generation_id"] = UUID(values["generation_id"])
        return RecordSchema(**values)

    def _write_record(self, directory: Path, record: RecordSchema) -> None:
        values = asdict(record)
        values["hash"] = record.hash.hex()
        values["generation_id"] = str(record.generation_id)
        pending = directory / ".record.json.tmp"
        pending.write_text(json.dumps(values, ensure_ascii=False), encoding="utf-8")
        pending.replace(directory / self.record_file)

    @contextmanager
    def _new_record_directory(self, record_id: int):
        directory = self._record_path(record_id)
        directory.mkdir(mode=0o777)
        try:
            yield directory
        except Exception as error:
            try:
                shutil.rmtree(directory)
            except OSError as cleanup_error:
                raise RuntimeError(f"{error}; could not remove incomplete record {record_id}: {cleanup_error}") from error
            raise

    @staticmethod
    def _document_record(
        filepath: Path, logical_uri: str | Path | None, file_hash: bytes, metadata_text: str, doc_type: str
    ) -> RecordSchema:
        media = doc_type.rsplit(",", 1)[-1]
        mime_type = (
            (media if "/" in media else guess_type(f"document.{media}")[0])
            or guess_type(str(logical_uri))[0]
            or "application/octet-stream"
        )
        metadata = {"file_uri": str(logical_uri), "doc_type": doc_type}
        if metadata_text:
            metadata["comment"] = metadata_text
        return RecordSchema(
            filepath=str(filepath), hash=file_hash, generation_id=uuid4(), mime_type=mime_type,
            roi={}, metadata=metadata,
        )

    def init_record_from_path(
        self, file_uri: str | Path, unique_id: int, *,
        logical_file_uri: str | Path | None = None,
        metadata_text: str = "", doc_type: str = "", preserveOriginal: int = 1,
    ) -> RecordSchema:
        with self._new_record_directory(unique_id) as directory:
            filepath = directory / self.payload
            if preserveOriginal:
                shutil.copyfile(file_uri, filepath)
            else:
                shutil.move(str(file_uri), str(filepath))
            with filepath.open("rb") as payload:
                file_hash = file_digest(payload, "sha256").digest()
            logical_uri = file_uri if logical_file_uri is None else logical_file_uri
            record = self._document_record(filepath, logical_uri, file_hash, metadata_text, doc_type)
            self._write_record(directory, record)
        return record

    def init_record_from_data(
        self, file_uri: str | Path | None, unique_id: int, data: bytes, *,
        metadata_text: str = "", doc_type: str = "",
    ) -> RecordSchema:
        if "base64" in doc_type.split(","):
            data = base64.b64decode(data)
        data = prepare_doc_data(data)
        with self._new_record_directory(unique_id) as directory:
            filepath = directory / self.payload
            filepath.write_bytes(data)
            record = self._document_record(filepath, file_uri, sha256(data).digest(), metadata_text, doc_type)
            self._write_record(directory, record)
        return record

    def attach_chunk(
        self, parent_id: int, unique_id: int, data: bytes, *, metadata_text: str = "",
    ) -> tuple[RecordSchema, RecordSchema]:
        parent = self._load_record(parent_id)
        if parent is None:
            raise ValueError(f"Parent document id={parent_id} does not exist in persistent storage")
        if parent.parent_id != 0:
            raise ValueError(f"Record id={parent_id} is not a full document")

        data = prepare_doc_data(data)
        if "base64" in parent.metadata.get("doc_type", "").split(","):
            data = base64.b64decode(data)
        offset = self.read_record_data(parent).find(data)
        if offset < 0:
            raise ValueError(f"Chunk content cannot be found in parent document id={parent_id}")

        record = RecordSchema(
            filepath=parent.filepath, hash=sha256(data).digest(),
            generation_id=parent.generation_id, mime_type=parent.mime_type,
            parent_id=parent_id, roi={"type": "byte_range", "offset": offset, "size": len(data)},
            metadata={"comment": metadata_text} if metadata_text else {},
        )
        with self._new_record_directory(unique_id) as directory:
            self._write_record(directory, record)
        return parent, record

    def get_records(self, record_ids: IdSelection) -> dict[int, RecordSchema]:
        records = {}
        for record_id in expand_ids(record_ids):
            record = self._load_record(record_id)
            if record is not None:
                records[record_id] = record
        return records

    def get_all_records(self) -> dict[int, RecordSchema]:
        if not self.directory.is_dir():
            return {}
        return self.get_records(
            int(path.name) for path in self.directory.iterdir()
            if path.name.isascii() and path.name.isdecimal() and path.is_dir()
        )

    def delete_records(self, record_ids: IdSelection, cascade_delete: bool = True) -> tuple[int, list[int]]:
        requested_ids = expand_ids(record_ids)
        selected = self.get_records(requested_ids)
        not_deleted = []
        failed = []
        deleted = 0
        parents = set()

        for uid in requested_ids:
            record = selected.get(uid)
            path = self._record_path(uid)
            if record is None and not path.is_dir():
                not_deleted.append(uid)
                # Retrying deletion after parent removal must also find orphaned children.
                parents.add(uid)
                continue
            try:
                shutil.rmtree(path)
            except OSError:
                failed.append(uid)
                continue
            deleted += 1
            if record is None or record.parent_id == 0:
                parents.add(uid)

        if cascade_delete and parents:
            requested = set(requested_ids)
            for uid, record in self.get_all_records().items():
                if uid in requested or record.parent_id not in parents:
                    continue
                try:
                    shutil.rmtree(self._record_path(uid))
                except OSError:
                    failed.append(uid)
                else:
                    deleted += 1
        if failed:
            raise RuntimeError(f"Could not delete file storage records: {failed}")
        return deleted, not_deleted

    def read_record_data(self, record: RecordSchema) -> bytes:
        return Path(record.filepath).read_bytes()

    @classmethod
    @contextmanager
    def create_instance(cls, config: RuntimeConfig):
        value = config.options.get("storage_uri")
        if not value:
            raise ValueError("Persistent storage requires storage_uri")
        yield cls(Path(value))
