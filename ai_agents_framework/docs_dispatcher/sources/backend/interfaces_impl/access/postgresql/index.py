"""Internal mappings between the shared record and the index rows."""

from dataclasses import dataclass, field
from uuid import UUID

from interfaces.schema import RecordSchema


@dataclass(frozen=True)
class FileEntry:
    id: int
    filepath: str
    file_hash: bytes
    generation_id: UUID
    mime_type: str

    @classmethod
    def from_record(cls, storage_id: int, record: RecordSchema) -> "FileEntry":
        return cls(storage_id, record.filepath, record.hash, record.generation_id, record.mime_type)


@dataclass(frozen=True)
class ChunkEntry:
    chunk_id: str
    parent_id: int
    generation_id: UUID
    chunk_hash: bytes
    roi: dict
    metadata: dict = field(default_factory=dict)

    @classmethod
    def from_record(cls, storage_id: int, record: RecordSchema) -> "ChunkEntry":
        return cls(
            str(storage_id), record.parent_id, record.generation_id, record.hash,
            record.roi.to_json_fields(), record.metadata,
        )
