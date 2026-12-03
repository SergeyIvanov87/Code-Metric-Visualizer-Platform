"""Launch generated filesystem API services around each functional test."""

import os
from pathlib import Path
import shutil
import subprocess

import pytest

import console_server
from api_schema_utils import compose_api_queries_pipe_names
from services_utils import build_and_launch_services
from settings import Settings
from utils import get_api_queries, wait_until_pipe_exist


def launch_detached_service(server_script_path, server_env, args):
    del args
    return subprocess.Popen(
        server_script_path,
        env=server_env,
        start_new_session=True,
    )


@pytest.fixture(scope="function", autouse=True)
def run_around_tests(monkeypatch):
    settings = Settings()
    api_schema_dir = os.environ["API_SCHEMA_DIR"]
    shutil.rmtree(settings.api_dir, ignore_errors=True)
    monkeypatch.setattr(
        console_server,
        "launch_detached",
        launch_detached_service,
    )

    generated_api_path = Path(settings.work_dir) / "generated"
    shutil.rmtree(generated_api_path, ignore_errors=True)
    generated_api_path.mkdir()

    servers = []
    try:
        servers = build_and_launch_services(
            api_schema_dir,
            settings.work_dir,
            str(generated_api_path),
            settings.api_dir,
        )

        queries = get_api_queries(api_schema_dir, settings.domain_name_api_entry)
        for query in queries.values():
            for pipe_path in compose_api_queries_pipe_names(settings.api_dir, query):
                wait_until_pipe_exist(pipe_path, max_cycles_count=100)

        yield generated_api_path
    finally:
        for server in servers:
            console_server.kill_detached(server)
        for server in servers:
            try:
                server.wait(timeout=3)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=3)
