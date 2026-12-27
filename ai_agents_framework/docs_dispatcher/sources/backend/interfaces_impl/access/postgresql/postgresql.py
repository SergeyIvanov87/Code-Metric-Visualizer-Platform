"""PostgreSQL operations for the file registry and its chunk metadata."""

from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Mapping
from uuid import UUID, uuid4

from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert

from interfaces import RuntimeConfig
from interfaces.access import AccessRecordEntryInterface
from interfaces.schema.index import ChunkEntry, FileEntry, IndexEntry, IndexId, chunk_identifier
from . import database
from .models import ChunkRecord, FileRecord, record_ids


class PostgresqlAccessRecordEntry(AccessRecordEntryInterface):
    def __init__(self, session):
        self.session = session

    @classmethod
    @contextmanager
    def create_instance(cls, config: RuntimeConfig):
        options = config.options
        db_uri = options.get("postgresql_db_uri") or options.get("db_uri")
        if not db_uri:
            raise ValueError("PostgreSQL access requires postgresql_db_uri or db_uri")
        engine = database.create_engine(
            Path(options["db_login_secret"]), Path(options["db_pwd_secret"]), db_uri
        )
        try:
            database.initialize_schema(engine)
            with database.create_session(engine) as session:
                yield cls(session)
        finally:
            engine.dispose()

    @contextmanager
    def _write(self):
        try:
            yield
            self.session.commit()
        except BaseException:
            self.session.rollback()
            raise

    def begin_file_sync(
        self, filepath: str, file_hash: bytes, mime_type: str
    ) -> tuple[int, UUID] | None:
        """Register a new file version, or return None for an unchanged hash."""
        incoming = insert(FileRecord).values(
            filepath=filepath, file_hash=file_hash, mime_type=mime_type, generation_id=uuid4()
        )
        statement = incoming.on_conflict_do_update(
            index_elements=[FileRecord.filepath],
            set_={
                "file_hash": incoming.excluded.file_hash,
                "generation_id": incoming.excluded.generation_id,
                "mime_type": incoming.excluded.mime_type,
                "updated_at": func.now(),
            },
            where=FileRecord.file_hash != incoming.excluded.file_hash,
        ).returning(FileRecord.id, FileRecord.generation_id)
        with self._write():
            row = self.session.execute(statement).one_or_none()
            return (row.id, row.generation_id) if row is not None else None

    def _lock_generation(self, parent_id: int, generation_id: UUID) -> bool:
        # Compatible with other chunk writers. A file generation change must
        # wait until the chunk write or cleanup commits.
        self.session.execute(text("LOCK TABLE files IN ROW EXCLUSIVE MODE"))
        statement = (
            select(FileRecord.id)
            .where(FileRecord.id == parent_id, FileRecord.generation_id == generation_id)
            .with_for_update(read=True)
        )
        return self.session.scalar(statement) is not None

    def upsert_chunk(
        self, parent_id: int, generation_id: UUID, chunk_index: int,
        chunk_hash: bytes, roi: dict, metadata: dict | None = None,
    ) -> str | None:
        """Store an ROI for the current generation. A superseded worker returns None."""
        chunk_id = chunk_identifier(parent_id, chunk_index, chunk_hash)
        incoming = insert(ChunkRecord).values(
            chunk_id=chunk_id, parent_id=parent_id, generation_id=generation_id,
            chunk_index=chunk_index, chunk_hash=chunk_hash, roi=roi,
            metadata_json=metadata if metadata is not None else {},
        )
        with self._write():
            if not self._lock_generation(parent_id, generation_id):
                return None
            self.session.execute(incoming.on_conflict_do_update(
                index_elements=[ChunkRecord.chunk_id],
                set_={
                    "generation_id": incoming.excluded.generation_id,
                    "roi": incoming.excluded.roi,
                    "metadata": incoming.excluded.metadata,
                },
            ))
        return chunk_id

    def get_chunks(self, chunk_ids: Iterable[str], *, include_stale: bool = False) -> dict[str, dict]:
        """Resolve vector IDs to file paths, hashes and ROIs."""
        ids = tuple(chunk_ids)
        if not ids:
            return {}
        statement = (
            select(
                ChunkRecord.chunk_id, ChunkRecord.parent_id, ChunkRecord.chunk_index,
                ChunkRecord.generation_id, ChunkRecord.chunk_hash, ChunkRecord.roi,
                ChunkRecord.metadata_json.label("metadata"), FileRecord.filepath, FileRecord.file_hash,
            )
            .join(FileRecord, FileRecord.id == ChunkRecord.parent_id)
            .where(ChunkRecord.chunk_id.in_(ids))
        )
        if not include_stale:
            statement = statement.where(ChunkRecord.generation_id == FileRecord.generation_id)
        return {row["chunk_id"]: dict(row) for row in self.session.execute(statement).mappings()}

    def delete_stale_chunks(self, parent_id: int, generation_id: UUID) -> list[str]:
        """Remove older chunks only if the caller still owns the file generation."""
        with self._write():
            if not self._lock_generation(parent_id, generation_id):
                return []
            statement = (
                delete(ChunkRecord)
                .where(ChunkRecord.parent_id == parent_id, ChunkRecord.generation_id != generation_id)
                .returning(ChunkRecord.chunk_id)
            )
            return list(self.session.scalars(statement))

    @contextmanager
    def persistent_write(self, *, reconcile: bool = False):
        """Keep ID allocation and persistent writes ordered with disk reconciliation."""
        with self._write():
            if reconcile:
                self.session.execute(text("LOCK TABLE files IN SHARE ROW EXCLUSIVE MODE"))
                self.session.execute(text("LOCK TABLE chunks IN SHARE ROW EXCLUSIVE MODE"))
            else:
                self.session.execute(text("LOCK TABLE files IN ROW EXCLUSIVE MODE"))
            yield

    def create_unique_ids(self, count: int = 1) -> tuple[int, ...]:
        if count < 0:
            raise ValueError("ID count must be nonnegative")
        return tuple(self.session.scalar(select(record_ids.next_value())) for _ in range(count))

    def advance_record_ids(self, highest_id: int) -> None:
        # The reconciliation transaction excludes allocators and never rewinds the sequence.
        self.session.execute(text("""
            SELECT setval('doc_storage_record_id_seq', :highest_id)
            WHERE :highest_id > COALESCE(pg_sequence_last_value('doc_storage_record_id_seq'), 0)
        """), {"highest_id": highest_id})

    def lock_documents(self, ids: Iterable[int]) -> None:
        ids, _ = self._split_ids(ids)
        statement = (
            select(FileRecord.id)
            .where(FileRecord.id.in_(ids))
            .order_by(FileRecord.id)
            .with_for_update(key_share=True)
        )
        self.session.execute(statement).all()

    @staticmethod
    def _values(entry: IndexEntry) -> dict:
        values = vars(entry).copy()
        if isinstance(entry, ChunkEntry):
            values["metadata_json"] = values.pop("metadata")
        return values

    def create_records_by_ids(self, records_by_id: Mapping[IndexId, IndexEntry]) -> int:
        files, chunks = [], []
        for record_id, entry in records_by_id.items():
            if isinstance(entry, FileEntry):
                entry_id = entry.id
                files.append(FileRecord(**self._values(entry)))
            else:
                entry_id = entry.chunk_id
                chunks.append(ChunkRecord(**self._values(entry)))
            if record_id != entry_id:
                raise ValueError(f"Entry ID {entry_id!r} does not match insert key {record_id!r}")
        for rows in (files, chunks):
            if rows:
                self.session.add_all(rows)
                self.session.flush()
        return len(records_by_id)

    def update_record_by_id(self, unique_id: IndexId, record: IndexEntry) -> int:
        return self.update_records_by_ids({unique_id: record})

    def update_records_by_ids(self, records_by_id: Mapping[IndexId, IndexEntry]) -> int:
        updated = 0
        for record_id, entry in records_by_id.items():
            model = FileRecord if isinstance(entry, FileEntry) else ChunkRecord
            row = self.session.get(model, record_id)
            if row is None:
                continue
            values = self._values(entry)
            if isinstance(entry, FileEntry):
                if entry.id != record_id:
                    raise ValueError("A file ID cannot change")
                values["updated_at"] = func.now()
            for field, value in values.items():
                setattr(row, field, value)
            updated += 1
        self.session.flush()
        return updated

    @staticmethod
    def _file_entry(row: FileRecord) -> FileEntry:
        return FileEntry(row.id, row.filepath, row.file_hash, row.generation_id, row.mime_type)

    @staticmethod
    def _chunk_entry(row: ChunkRecord) -> ChunkEntry:
        return ChunkEntry(
            row.chunk_id, row.parent_id, row.chunk_index, row.generation_id,
            row.chunk_hash, row.roi, row.metadata_json,
        )

    @staticmethod
    def _split_ids(record_ids: Iterable[IndexId]) -> tuple[list[int], list[str]]:
        files, chunks = [], []
        for record_id in dict.fromkeys(record_ids):
            if isinstance(record_id, int):
                # SQL file keys are signed bigints. An out-of-range API ID is absent.
                if 0 <= record_id < 2**63:
                    files.append(record_id)
            else:
                chunks.append(record_id)
        return files, chunks

    def get_records(self, record_ids: Iterable[IndexId]) -> list[IndexEntry]:
        file_ids, chunk_ids = self._split_ids(record_ids)
        files = self.session.scalars(select(FileRecord).where(FileRecord.id.in_(file_ids))) if file_ids else ()
        chunks = (
            self.session.scalars(select(ChunkRecord).where(ChunkRecord.chunk_id.in_(chunk_ids)))
            if chunk_ids else ()
        )
        return [self._file_entry(row) for row in files] + [self._chunk_entry(row) for row in chunks]

    def get_all_records(self, *, filepath_prefix: str | None = None) -> list[IndexEntry]:
        files = select(FileRecord)
        chunks = select(ChunkRecord)
        if filepath_prefix is not None:
            inside_scope = FileRecord.filepath.startswith(filepath_prefix, autoescape=True)
            files = files.where(inside_scope)
            chunks = chunks.join(FileRecord, FileRecord.id == ChunkRecord.parent_id).where(inside_scope)
        return [
            *map(self._file_entry, self.session.scalars(files)),
            *map(self._chunk_entry, self.session.scalars(chunks)),
        ]

    def get_document_chunks(self, document_ids: Iterable[int]) -> list[ChunkEntry]:
        file_ids, _ = self._split_ids(document_ids)
        if not file_ids:
            return []
        rows = self.session.scalars(
            select(ChunkRecord)
            .join(FileRecord, FileRecord.id == ChunkRecord.parent_id)
            .where(
                FileRecord.id.in_(file_ids),
                FileRecord.generation_id == ChunkRecord.generation_id,
            )
        )
        return [self._chunk_entry(row) for row in rows]

    def delete_records(self, record_ids: Iterable[IndexId]) -> tuple[int, list[IndexId]]:
        requested_ids = list(dict.fromkeys(record_ids))
        file_ids, chunk_ids = self._split_ids(requested_ids)
        if not file_ids and not chunk_ids:
            return 0, requested_ids
        deleted_chunks = list(self.session.scalars(
            delete(ChunkRecord).where(
                ChunkRecord.chunk_id.in_(chunk_ids), ChunkRecord.parent_id.not_in(file_ids)
            ).returning(ChunkRecord.chunk_id)
        )) if chunk_ids else []
        # Count child rows removed by the foreign key once per deleted file.
        children = list(self.session.execute(
            select(ChunkRecord.parent_id, ChunkRecord.chunk_id).where(ChunkRecord.parent_id.in_(file_ids))
        )) if file_ids else []
        deleted_files = list(self.session.scalars(
            delete(FileRecord).where(FileRecord.id.in_(file_ids)).returning(FileRecord.id)
        )) if file_ids else []
        deleted_parents = set(deleted_files)
        cascaded = {chunk_id for parent_id, chunk_id in children if parent_id in deleted_parents}
        affected = deleted_parents | set(deleted_chunks) | cascaded
        return len(affected), [uid for uid in requested_ids if uid not in affected]

    def document_page(
        self, offset: int, limit: int, *, filepath_prefix: str | None = None
    ) -> tuple[int, list[FileEntry]]:
        if offset < 0 or limit < -1:
            raise ValueError("Invalid document pagination")
        documents = select(FileRecord)
        if filepath_prefix is not None:
            documents = documents.where(FileRecord.filepath.startswith(filepath_prefix, autoescape=True))
        total = self.session.scalar(select(func.count()).select_from(documents.subquery()))
        page = documents.order_by(FileRecord.id).offset(offset)
        if limit != -1:
            page = page.limit(limit)
        return total, [self._file_entry(row) for row in self.session.scalars(page)]
