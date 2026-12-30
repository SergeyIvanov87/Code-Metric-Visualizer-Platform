"""Backend-neutral metadata stored with each document or chunk."""

from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any
from uuid import UUID


_TEXT_APPLICATION_SUBTYPES = {
    "ecmascript", "javascript", "json", "jsonl", "ndjson", "sql", "toml",
    "x-httpd-php", "x-javascript", "x-ndjson", "x-sh", "x-shellscript",
    "x-toml", "x-yaml", "xml", "yaml",
}


@dataclass
class RegionOfInterest:
    """A byte range tagged with the MIME type of its parent document."""

    _data: dict = field(default_factory=dict)

    @staticmethod
    def supports_byte_range(mime_type: str) -> bool:
        media_type = mime_type.split(";", 1)[0].strip().lower()
        category, _, subtype = media_type.partition("/")
        return category == "text" or (
            category == "application"
            and (subtype in _TEXT_APPLICATION_SUBTYPES or subtype.endswith(("+json", "+xml")))
        )

    def set_specific_roi(self, roi_type: str, parent_data: bytes, data: bytes) -> None:
        self._require_byte_range(roi_type)
        offset = parent_data.find(data)
        if offset < 0:
            raise ValueError("the chunk content cannot be found in the parent document")
        self._data = {"type": roi_type, "offset": offset, "size": len(data)}

    def get_specific_roi(self, roi_type: str, parent_data: bytes) -> bytes:
        self._require_byte_range(roi_type)
        if not isinstance(self._data, dict) or self._data.get("type") != roi_type:
            raise ValueError(f"ROI type does not match the parent MIME type {roi_type}")
        offset, size = self._data.get("offset"), self._data.get("size")
        if type(offset) is not int or type(size) is not int or offset < 0 or size < 0:
            raise ValueError(f"invalid offset={offset} or size={size}")
        end = offset + size
        if end > len(parent_data):
            raise ValueError(f"range [{offset}, {end}) exceeds parent document size {len(parent_data)}")
        return parent_data[offset:end]

    def _require_byte_range(self, roi_type: str) -> None:
        if not self.supports_byte_range(roi_type):
            raise ValueError(f"byte-range ROI is unsupported for parent MIME type {roi_type}")

    def to_json_fields(self) -> dict:
        return self._data.copy()


@dataclass(kw_only=True)
class RecordSchema:
    """The record ID is supplied by its storage directory."""

    filepath: str
    hash: bytes
    generation_id: UUID
    mime_type: str
    parent_id: int = 0
    roi: RegionOfInterest
    metadata: dict = field(default_factory=dict)

    @property
    def id(self) -> int | None:
        directory_name = Path(self.filepath).parent.name
        return int(directory_name) if self.is_valid_record_name(directory_name) else None

    @staticmethod
    def is_valid_record_name(directory_name: str) -> bool:
        return directory_name.isascii() and directory_name.isdecimal()

    @staticmethod
    def is_chunk(record_id: int | None, parent_id: int) -> bool:
        return record_id is not None and parent_id != 0 and parent_id != record_id

    @property
    def file_uri(self) -> str:
        return self.metadata.get("file_uri", self.filepath)

    @property
    def doc_type(self) -> str:
        return self.metadata.get("doc_type", self.mime_type)

    def to_json_fields(self) -> tuple[dict, dict]:
        return (
            {
                "filepath": self.filepath,
                "hash": self.hash.hex(),
                "generation_id": str(self.generation_id),
                "mime_type": self.mime_type,
                "metadata": self.metadata,
            },
            {"parent_id": self.parent_id, "roi": self.roi.to_json_fields()},
        )

    @classmethod
    def create_from_json(cls, fields: dict, extension: dict, *, filepath: str) -> "RecordSchema":
        return cls(
            filepath=filepath,
            hash=bytes.fromhex(fields["hash"]),
            generation_id=UUID(fields["generation_id"]),
            mime_type=fields["mime_type"],
            parent_id=extension["parent_id"],
            roi=RegionOfInterest(extension["roi"]),
            metadata=fields["metadata"],
        )

    def get_indexed_fields(self) -> set[str]:
        if self.parent_id == 0:
            return set()
        if self.parent_id == self.id:
            return {"filepath", "hash", "generation_id", "mime_type"}
        return {"parent_id", "roi", "hash", "generation_id", "metadata"}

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
