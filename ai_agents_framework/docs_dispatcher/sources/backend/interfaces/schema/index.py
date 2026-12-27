"""Records in the document index, independent of the database implementation."""

from dataclasses import dataclass, field
from uuid import UUID


@dataclass(frozen=True)
class FileEntry:
    id: int
    filepath: str
    file_hash: bytes
    generation_id: UUID
    mime_type: str


@dataclass(frozen=True)
class ChunkEntry:
    chunk_id: str
    parent_id: int
    chunk_index: int
    generation_id: UUID
    chunk_hash: bytes
    roi: dict
    metadata: dict = field(default_factory=dict)


IndexId = int | str
IndexEntry = FileEntry | ChunkEntry


def chunk_identifier(parent_id: int, chunk_index: int, chunk_hash: bytes) -> str:
    return f"{parent_id}:{chunk_index}:{chunk_hash.hex()}"
