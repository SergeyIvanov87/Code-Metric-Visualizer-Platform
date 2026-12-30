import sys
from pathlib import Path

from sqlalchemy import create_engine as sa_create_engine
from sqlalchemy import inspect, text
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


def create_engine(login_secret_path: Path, pwd_secret_path: Path, db_uri: str) -> Engine:
    if "://" not in db_uri:
        db_uri = f"postgresql://{db_uri}"
    url = make_url(db_uri)
    if url.drivername not in ("postgresql", "postgresql+psycopg2"):
        raise ValueError("Expected a PostgreSQL database URI")
    # Keep userinfo and query parameters out of logs and stdout reserved for API results.
    endpoint = URL.create("postgresql", host=url.host, port=url.port, database=url.database)
    print(f"Dispatcher database: {endpoint}", file=sys.stderr)
    url = url.set(
        drivername="postgresql+psycopg2",
        username=login_secret_path.read_text().strip(),
        password=pwd_secret_path.read_text().strip(),
    )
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
    # Each DDL check must see changes committed by the previous lock holder.
    with (
        engine.connect().execution_options(isolation_level="READ COMMITTED") as connection,
        connection.begin(),
    ):
        schema = inspect(connection)
        if schema.has_table("files") and schema.has_table("chunks"):
            return
        # create_all checks again under the transaction lock before running DDL.
        connection.execute(text("SELECT pg_advisory_xact_lock(hashtext('doc_storage_schema'))"))
        Base.metadata.create_all(connection)
