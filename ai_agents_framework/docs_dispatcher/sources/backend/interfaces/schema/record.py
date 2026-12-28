"""Backend-neutral metadata stored with each document or chunk."""

from dataclasses import dataclass, field
from uuid import UUID


@dataclass(kw_only=True)
class RecordSchema:
    """The record ID is supplied by its storage directory."""

    filepath: str
    hash: bytes
    generation_id: UUID
    mime_type: str
    parent_id: int = 0
    roi: dict
    metadata: dict = field(default_factory=dict)
