"""PostgreSQL operations for the file registry and its chunk metadata."""

from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Mapping

from sqlalchemy import delete, func, select, text

from id_ranges import IdSelection, expand_ids

from interfaces import RecordSchema, RuntimeConfig
from interfaces.access import AccessRecordEntryInterface
from interfaces.schema import RegionOfInterest
from .index import ChunkEntry, FileEntry
from . import database
from .models import ChunkRecord, FileRecord, record_ids


class PostgresqlAccessRecordEntry(AccessRecordEntryInterface):
    def __init__(self, session):
        self._session = session
        self._initialized = False

    @property
    def session(self):
        if not self._initialized:
            database.initialize_schema(self._session.get_bind())
            self._initialized = True
        return self._session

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
            with database.create_session(engine) as session:
                yield cls(session)
        finally:
            engine.dispose()

    @contextmanager
    def _transaction(self):
        try:
            yield
            self.session.commit()
        except BaseException:
            self.session.rollback()
            raise

    def create_unique_ids(self, count: int = 1) -> Iterable[int]:
        if count < 0:
            raise ValueError("count must be greater than or equal to 0")
        if not count:
            return ()

        with self._transaction():
            self.session.execute(text("SELECT pg_advisory_xact_lock_shared(hashtext('doc_storage_record_ids'))"))
            return tuple(self.session.scalar(select(record_ids.next_value())) for _ in range(count))

    def _advance_record_ids(self, highest_id: int) -> None:
        last_id = self.session.scalar(text("SELECT pg_sequence_last_value('doc_storage_record_id_seq')"))
        if highest_id <= (last_id or 0):
            return
        self.session.execute(text("SELECT pg_advisory_xact_lock(hashtext('doc_storage_record_ids'))"))
        self.session.execute(text("""
            SELECT setval('doc_storage_record_id_seq', :highest_id)
            WHERE :highest_id > COALESCE(pg_sequence_last_value('doc_storage_record_id_seq'), 0)
        """), {"highest_id": highest_id})

    @staticmethod
    def _values(record_id: int, record: RecordSchema) -> dict:
        if record_id == record.parent_id:
            return vars(FileEntry.from_record(record_id, record))
        values = vars(ChunkEntry.from_record(record_id, record)).copy()
        values["metadata_json"] = values.pop("metadata")
        return values

    def create_records_by_ids(
        self,
        records_by_id: Mapping[int, RecordSchema],
    ) -> int:
        if not records_by_id:
            return 0

        files, chunks = [], []
        for record_id, record in records_by_id.items():
            values = self._values(record_id, record)
            if record_id == record.parent_id:
                files.append(FileRecord(**values))
            else:
                chunks.append(ChunkRecord(**values))

        with self._transaction():
            # Explicit IDs from storage recovery can be ahead of the sequence.
            self._advance_record_ids(max(records_by_id))
            self.session.add_all(files)
            self.session.flush()
            self.session.add_all(chunks)
        return len(files) + len(chunks)

    def update_record_by_id(self, unique_id: int, record: RecordSchema) -> int:
        return self.update_records_by_ids({unique_id: record})

    def update_records_by_ids(self, records_by_id: Mapping[int, RecordSchema]) -> int:
        if not records_by_id:
            return 0

        updated = 0
        with self._transaction():
            for record_id, record in records_by_id.items():
                if record_id == record.parent_id:
                    row = self.session.get(FileRecord, record_id)
                else:
                    row = self.session.get(ChunkRecord, str(record_id))
                if row is None:
                    continue
                for field, value in self._values(record_id, record).items():
                    setattr(row, field, value)
                if isinstance(row, FileRecord):
                    row.updated_at = func.now()
                updated += 1
        return updated

    @staticmethod
    def _record(row: FileRecord) -> RecordSchema:
        return RecordSchema(
            filepath=row.filepath, hash=row.file_hash, generation_id=row.generation_id,
            mime_type=row.mime_type, parent_id=row.id, roi=RegionOfInterest(),
        )

    @staticmethod
    def _chunk_record(row: ChunkRecord, parent: FileRecord) -> RecordSchema:
        parent_payload = Path(parent.filepath)
        parent_directory = parent_payload.parent
        storage_root = parent_directory.parent
        filepath = storage_root / row.chunk_id / parent_payload.name
        return RecordSchema(
            filepath=str(filepath), hash=row.chunk_hash, generation_id=row.generation_id,
            mime_type=parent.mime_type, parent_id=row.parent_id,
            roi=RegionOfInterest(row.roi), metadata=row.metadata_json,
        )

    def get_records(self, record_ids: IdSelection) -> list[RecordSchema]:
        requested_ids = expand_ids(record_ids)
        file_ids = [uid for uid in requested_ids if 0 <= uid < 2**63]
        files = self.session.scalars(select(FileRecord).where(FileRecord.id.in_(file_ids)))
        chunks = self.session.execute(
            select(ChunkRecord, FileRecord).join(FileRecord, FileRecord.id == ChunkRecord.parent_id)
            .where(ChunkRecord.chunk_id.in_(str(uid) for uid in requested_ids))
        )
        return [self._record(row) for row in files] + [self._chunk_record(row, parent) for row, parent in chunks]

    def get_all_records(self) -> list[RecordSchema]:
        files = self.session.scalars(select(FileRecord))
        chunks = self.session.execute(
            select(ChunkRecord, FileRecord).join(FileRecord, FileRecord.id == ChunkRecord.parent_id)
        )
        return [self._record(row) for row in files] + [self._chunk_record(row, parent) for row, parent in chunks]

    def delete_records(
        self,
        record_ids: IdSelection,
        cascade_delete: bool = True,
    ) -> tuple[int, list[int]]:
        requested_ids = expand_ids(record_ids)
        if not requested_ids:
            return 0, []
        with self._transaction():
            deleted_ids = self._delete_records(requested_ids, cascade_delete)
        return len(deleted_ids), [uid for uid in requested_ids if uid not in deleted_ids]

    def _delete_records(self, record_ids: list[int], cascade_delete: bool) -> set[int | str]:
        file_ids = [uid for uid in record_ids if 0 <= uid < 2**63]
        deleted_chunks = set(self.session.scalars(
            delete(ChunkRecord).where(ChunkRecord.chunk_id.in_(str(uid) for uid in record_ids))
            .returning(ChunkRecord.chunk_id)
        ))
        children = list(self.session.execute(
            select(ChunkRecord.parent_id, ChunkRecord.chunk_id).where(ChunkRecord.parent_id.in_(file_ids))
        ))
        if not cascade_delete and children:
            parents_with_children = {parent_id for parent_id, _ in children}
            file_ids = [uid for uid in file_ids if uid not in parents_with_children]
        deleted_files = set(self.session.scalars(
            delete(FileRecord).where(FileRecord.id.in_(file_ids)).returning(FileRecord.id)
        ))
        deleted_chunks.update(chunk_id for parent_id, chunk_id in children if parent_id in deleted_files)
        return deleted_files | {
            int(chunk_id) if chunk_id.isascii() and chunk_id.isdecimal() else chunk_id
            for chunk_id in deleted_chunks
        }

    def document_page(self, offset: int, limit: int) -> tuple[int, list[RecordSchema]]:
        total = self.session.query(func.count(FileRecord.id)).scalar()
        if offset < 0 or limit < -1:
            raise ValueError("Invalid document pagination")
        page = select(FileRecord).order_by(FileRecord.id).offset(offset)
        if limit != -1:
            page = page.limit(limit)
        return int(total), [self._record(row) for row in self.session.scalars(page)]
