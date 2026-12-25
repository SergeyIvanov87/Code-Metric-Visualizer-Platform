from pathlib import Path
from typing import overload

from sqlalchemy import create_engine as sa_create_engine
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


@overload
def create_engine(db_uri: str) -> Engine:
    ...


@overload
def create_engine(
    login_secret_path: Path,
    pwd_secret_path: Path,
    db_uri: str,
) -> Engine:
    ...


def create_engine(*args) -> Engine:
    if len(args) == 1:
        (db_uri,) = args
        url = make_url(db_uri)
    elif len(args) == 3:
        login_secret_path, pwd_secret_path, db_uri = args
        if "://" not in db_uri:
            db_uri = f"postgresql://{db_uri}"
        url = make_url(db_uri).set(
            username=Path(login_secret_path).read_text().strip(),
            password=Path(pwd_secret_path).read_text().strip(),
        )
    else:
        raise TypeError("create_engine expects either 1 or 3 positional arguments")

    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+psycopg2")
    if url.drivername not in ("postgresql+psycopg2", "sqlite"):
        raise ValueError("Expected a PostgreSQL or SQLite database URI")
    return sa_create_engine(url, echo=False, pool_pre_ping=True)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(
        autoflush=False,
        autocommit=False,
        bind=engine,
    )


def create_session(engine: Engine) -> Session:
    return create_session_factory(engine)()


class Base(DeclarativeBase):
    pass


def initialize_schema(engine: Engine) -> None:
    Base.metadata.create_all(engine)
    inspector = inspect(engine)
    if "file_records" not in inspector.get_table_names():
        return

    columns = {column["name"] for column in inspector.get_columns("file_records")}
    if "doc_type" in columns:
        return

    with engine.begin() as connection:
        connection.execute(
            text("ALTER TABLE file_records ADD COLUMN doc_type VARCHAR(255) NOT NULL DEFAULT ''")
        )
