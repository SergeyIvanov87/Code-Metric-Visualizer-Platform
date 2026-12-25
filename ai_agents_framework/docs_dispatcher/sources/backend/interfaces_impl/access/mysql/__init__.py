"""Compatibility import for users of the original SQL access class."""

from ..postgresql import PostgresqlAccessRecordEntry as MysqlAccessRecordEntry

__all__ = ["MysqlAccessRecordEntry"]
