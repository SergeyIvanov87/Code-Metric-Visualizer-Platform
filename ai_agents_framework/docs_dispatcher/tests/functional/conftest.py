import os
from pathlib import Path

import psycopg2
import pytest

import dispatcher_api as api
from interfaces import RuntimeConfig


@pytest.fixture
def database_config():
    return RuntimeConfig(
        options={
            "db_uri": "postgresql://postgres:5432/rag_docs_database",
            "db_login_secret": "/run/secrets/dispatcher_test_db_login",
            "db_pwd_secret": "/run/secrets/dispatcher_test_db_password",
        },
        spec_path=Path(__file__),
    )


@pytest.fixture
def postgres_connection(database_config):
    options = database_config.options
    connection = psycopg2.connect(
        options["db_uri"],
        user=Path(options["db_login_secret"]).read_text().strip(),
        password=Path(options["db_pwd_secret"]).read_text().strip(),
    )
    connection.autocommit = True
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def created_record_ids():
    old_umask = os.umask(0)
    record_ids = []
    try:
        api.assert_sync_is_clean()
        yield record_ids
    finally:
        try:
            if record_ids:
                api.delete_docs(sorted(set(record_ids), reverse=True))
            api.assert_sync_is_clean()
        finally:
            os.umask(old_umask)
