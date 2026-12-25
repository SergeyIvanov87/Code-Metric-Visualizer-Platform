"""Compatibility imports for the original database module."""

from ..postgresql.database import (
    Base,
    create_engine,
    create_session,
    create_session_factory,
    initialize_schema,
)

__all__ = ["Base", "create_engine", "create_session", "create_session_factory", "initialize_schema"]
