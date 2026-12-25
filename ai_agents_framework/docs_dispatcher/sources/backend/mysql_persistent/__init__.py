"""Compatibility entry point for existing dispatcher settings."""

from .backend import MysqlPersistentBackend

backend = MysqlPersistentBackend

__all__ = ["MysqlPersistentBackend", "backend"]
