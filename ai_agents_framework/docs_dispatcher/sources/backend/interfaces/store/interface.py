"""Storage contract."""

from abc import ABC, abstractmethod
from contextlib import AbstractContextManager
from pathlib import Path
from typing import ClassVar, TYPE_CHECKING

from id_ranges import IdSelection

from interfaces.schema import RecordSchema


if TYPE_CHECKING:
    from interfaces import RuntimeConfig


class StorageRecordEntryInterface(ABC):
    """Define backend-neutral storage operations."""

    record_schema: ClassVar[type[RecordSchema]] = RecordSchema

    @abstractmethod
    def init_record_from_path(
        self, file_uri: str | Path, unique_id: int, *,
        logical_file_uri: str | Path | None = None,
        metadata_text: str = "", doc_type: str = "", preserveOriginal: int = 1,
    ) -> RecordSchema:
        """Create a full document and its metadata."""

    @abstractmethod
    def init_record_from_data(
        self, file_uri: str | Path | None, unique_id: int, data: bytes, *,
        metadata_text: str = "", doc_type: str = "",
    ) -> RecordSchema:
        """Create a full document and its metadata."""

    @abstractmethod
    def attach_chunk(
        self, parent_id: int, unique_id: int, data: bytes, *, metadata_text: str = "",
    ) -> tuple[RecordSchema, RecordSchema]:
        """Locate the bytes in the parent and return the parent and new chunk records."""

    @abstractmethod
    def delete_records(self, record_ids: IdSelection, cascade_delete: bool = True) -> tuple[int, list[int]]:
        """Delete selected records and optionally their children. Report IDs that were not deleted."""

    @abstractmethod
    def get_records(self, record_ids: IdSelection) -> dict[int, RecordSchema]:
        """Read selected records keyed by their storage IDs."""

    @abstractmethod
    def get_all_records(self) -> dict[int, RecordSchema]:
        """Read every stored document and chunk by its storage ID."""

    @abstractmethod
    def read_record_data(self, record: RecordSchema) -> bytes:
        """Read the payload at a stored record's filepath."""

    @abstractmethod
    def ensure_root(self) -> None:
        """Create the storage root when it does not exist."""

    @classmethod
    @abstractmethod
    def create_instance(cls, config: "RuntimeConfig") -> AbstractContextManager["StorageRecordEntryInterface"]:
        """Create a configured store context from backend-specific runtime options."""
