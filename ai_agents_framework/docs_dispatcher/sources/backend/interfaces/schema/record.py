"""Backend-neutral metadata stored with each document or chunk."""

from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any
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

    @property
    def id(self) -> int | None:
        directory_name = Path(self.filepath).parent.name
        return int(directory_name) if directory_name.isascii() and directory_name.isdecimal() else None

    @property
    def file_uri(self) -> str:
        return self.metadata.get("file_uri", self.filepath)

    @property
    def doc_type(self) -> str:
        return self.metadata.get("doc_type", self.mime_type)

    def get_difference(
        self,
        other: "RecordSchema",
    ) -> dict[str, tuple[Any, Any]]:
        """Return fields whose values differ as ``(self, other)`` pairs."""
        if not isinstance(other, RecordSchema):
            raise TypeError("other must be a RecordSchema")

        return {
            schema_field.name: (
                getattr(self, schema_field.name),
                getattr(other, schema_field.name),
            )
            for schema_field in fields(self)
            if getattr(self, schema_field.name)
            != getattr(other, schema_field.name)
        }
