"""Records in the document index, independent of the database implementation."""

import json
from dataclasses import dataclass, field
from hashlib import sha256
from uuid import UUID

from .record import RecordSchema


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
            record.roi, record.metadata,
        )


IndexId = int | str
IndexEntry = FileEntry | ChunkEntry


def chunk_identifier(parent_id: int, roi: dict, chunk_hash: bytes) -> str:
    """Identify a region for a file sync that has no persistent storage ID."""
    encoded_roi = json.dumps(roi, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return f"{parent_id}:{sha256(encoded_roi.encode()).hexdigest()}:{chunk_hash.hex()}"
