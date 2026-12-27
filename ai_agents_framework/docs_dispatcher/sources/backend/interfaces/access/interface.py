"""Database-neutral record access contract."""

from abc import ABC, abstractmethod
from contextlib import AbstractContextManager
from typing import Iterable, Mapping, TYPE_CHECKING

from interfaces.schema.index import ChunkEntry, FileEntry, IndexEntry, IndexId


if TYPE_CHECKING:
    from interfaces import RuntimeConfig


class AccessRecordEntryInterface(ABC):
    """Semantic record operations; no SQL, ORM, engine, or cursor in the API."""

    @classmethod
    @abstractmethod
    def create_instance(cls, config: "RuntimeConfig") -> AbstractContextManager["AccessRecordEntryInterface"]:
        """Create a configured access context and own its connection lifecycle."""

    @abstractmethod
    def create_unique_ids(self, count: int = 1) -> Iterable[int]:
        """Reserve numeric storage IDs without inserting placeholder rows."""

    @abstractmethod
    def create_records_by_ids(self, records_by_id: Mapping[IndexId, IndexEntry]) -> int:
        """Insert complete file or chunk entries under their native IDs."""

    @abstractmethod
    def update_record_by_id(self, unique_id: IndexId, record: IndexEntry) -> int:
        """Update a matching file or chunk entry, or return zero when absent."""

    @abstractmethod
    def update_records_by_ids(self, records_by_id: Mapping[IndexId, IndexEntry]) -> int:
        """Update entries by their current IDs, including chunks whose hash changed."""

    @abstractmethod
    def get_records(self, record_ids: Iterable[IndexId]) -> list[IndexEntry]:
        """Read files by numeric ID and chunks by deterministic string ID."""

    @abstractmethod
    def get_all_records(self, *, filepath_prefix: str | None = None) -> list[IndexEntry]:
        """Read files and their chunks, optionally scoped to a storage path prefix."""

    @abstractmethod
    def get_document_chunks(self, document_ids: Iterable[int]) -> list[ChunkEntry]:
        """Read the current-generation chunks for the given documents."""

    @abstractmethod
    def delete_records(self, record_ids: Iterable[IndexId]) -> tuple[int, list[IndexId]]:
        """Delete selected records and child chunks. Return the count and missing IDs."""

    @abstractmethod
    def document_page(
        self, offset: int, limit: int, *, filepath_prefix: str | None = None
    ) -> tuple[int, list[FileEntry]]:
        """Return the matching file count and a page ordered by ID."""
