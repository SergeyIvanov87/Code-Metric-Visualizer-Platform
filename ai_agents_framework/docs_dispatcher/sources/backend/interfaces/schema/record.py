"""Backend-neutral metadata stored with each document or chunk."""

from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, ClassVar
from uuid import UUID


@dataclass
class RegionOfInterest:
    """The JSON representation of a region in a parent document."""

    BYTE_RANGE: ClassVar[str] = "byte_range"
    _data: dict = field(default_factory=dict)

    def set_specific_roi(self, roi_type: str, *, offset: int, size: int) -> None:
        if roi_type != self.BYTE_RANGE:
            raise ValueError(f"Unsupported ROI type: {roi_type}")
        self._validate_byte_range(offset, size)
        self._data = {"type": roi_type, "offset": offset, "size": size}

    def get_specific_roi(self, roi_type: str) -> tuple[int, int]:
        if (
            roi_type != self.BYTE_RANGE
            or not isinstance(self._data, dict)
            or self._data.get("type") != roi_type
        ):
            raise ValueError(f"ROI does not contain a {roi_type}")
        offset, size = self._data.get("offset"), self._data.get("size")
        self._validate_byte_range(offset, size)
        return offset, size

    @staticmethod
    def _validate_byte_range(offset: object, size: object) -> None:
        if type(offset) is not int or type(size) is not int or offset < 0 or size < 0:
            raise ValueError(f"invalid offset={offset} or size={size}")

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
