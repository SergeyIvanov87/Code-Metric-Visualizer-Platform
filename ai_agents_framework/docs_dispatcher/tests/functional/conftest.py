import os

import pytest

import dispatcher_api as api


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
