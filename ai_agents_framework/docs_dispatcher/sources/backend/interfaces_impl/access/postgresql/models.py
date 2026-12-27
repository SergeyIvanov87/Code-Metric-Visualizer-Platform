from sqlalchemy import (
    BigInteger, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer,
    LargeBinary, Sequence, Text, Uuid, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB

from .database import Base


record_ids = Sequence("doc_storage_record_id_seq", data_type=BigInteger())


class FileRecord(Base):
    __tablename__ = "files"
    __table_args__ = (
        CheckConstraint("octet_length(file_hash) = 32", name="files_hash_length"),
    )

    id = Column(BigInteger, record_ids, server_default=record_ids.next_value(), primary_key=True)
    filepath = Column(Text(collation="C"), nullable=False, unique=True)
    file_hash = Column(LargeBinary, nullable=False)
    generation_id = Column(Uuid, nullable=False)
    mime_type = Column(Text, nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ChunkRecord(Base):
    __tablename__ = "chunks"
    __table_args__ = (
        CheckConstraint("octet_length(chunk_hash) = 32", name="chunks_hash_length"),
        CheckConstraint("chunk_index >= 0", name="chunks_nonnegative_index"),
        Index("idx_chunks_parent_gen", "parent_id", "generation_id"),
    )

    chunk_id = Column(Text(collation="C"), primary_key=True)
    parent_id = Column(BigInteger, ForeignKey("files.id", ondelete="CASCADE"), nullable=False)
    chunk_index = Column(Integer, nullable=False)
    generation_id = Column(Uuid, nullable=False)
    chunk_hash = Column(LargeBinary, nullable=False)
    roi = Column(JSONB, nullable=False)
    metadata_json = Column("metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb"))
