"""Compatibility import for the original persistent backend."""

from postgresql_persistent.backend import PostgresqlPersistentBackend as MysqlPersistentBackend

__all__ = ["MysqlPersistentBackend"]
