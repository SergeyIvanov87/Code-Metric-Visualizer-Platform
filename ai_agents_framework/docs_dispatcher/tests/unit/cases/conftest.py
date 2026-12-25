"""Isolate each database case, including dispatcher subprocesses, in its own schema."""

from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.dispatcher.runtime_config import load_runtime_config
from interfaces_impl.access.postgresql.database import Base, create_engine, create_session


@pytest.fixture
def db_engine(monkeypatch):
    options = load_runtime_config().options
    schema = f"case_{uuid4().hex}"
    engine = create_engine(
        Path(options["db_login_secret"]), Path(options["db_pwd_secret"]), options["db_uri"]
    )
    # libpq applies this to the test process and the CLI processes it launches.
    monkeypatch.setenv("PGOPTIONS", f"-c search_path={schema}")
    with engine.begin() as connection:
        connection.execute(CreateSchema(schema))
    try:
        yield engine
    finally:
        with engine.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        engine.dispose()


@pytest.fixture
def db_session(db_engine):
    Base.metadata.create_all(db_engine)
    with create_session(db_engine) as session:
        yield session
