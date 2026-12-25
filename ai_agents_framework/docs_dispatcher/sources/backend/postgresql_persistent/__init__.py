"""PostgreSQL and persistent-storage backend package."""

from .backend import PostgresqlPersistentBackend

backend = PostgresqlPersistentBackend

__all__ = ["PostgresqlPersistentBackend", "backend"]
