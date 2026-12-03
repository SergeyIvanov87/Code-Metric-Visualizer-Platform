"""Framework-neutral execution helpers for filesystem API queries."""

import json
import re
import socket
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from api_fs_query import APIQueryInterruptible
from api_schema_utils import compose_api_queries_pipe_names


DEFAULT_QUERY_TIMEOUT_SECONDS = 300.0


def load_api_schema(schema_path: Path) -> dict[str, Any]:
    """Load one filesystem API schema from JSON."""
    return json.loads(Path(schema_path).read_text(encoding="utf-8"))


def serialize_argument(value: Any) -> str:
    """Serialize one typed tool argument for the filesystem tokenizer."""
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def create_session_id(prefix: str) -> str:
    """Create a path-safe, request-unique inner session identifier."""
    safe_prefix = re.sub(r"[^A-Za-z0-9_.-]", "_", prefix or "tool")
    return f"{safe_prefix}_{socket.gethostname()}_{uuid4().hex}"


def create_api_query(
    api_mount_point: Path,
    schema: dict[str, Any],
    session_id: str,
) -> APIQueryInterruptible:
    """Create an interruptible client for one session-specific query."""
    pipes = compose_api_queries_pipe_names(api_mount_point, schema, session_id)
    return APIQueryInterruptible(pipes, remove_session_pipe_on_result_done=False)


def request_arguments(session_id: str, arguments: dict[str, str]) -> str:
    """Compose a newline-framed request payload without adding the newline."""
    pairs = [f"SESSION_ID={serialize_argument(session_id)}"]
    pairs.extend(f"{name}={value}" for name, value in arguments.items())
    return " ".join(pairs)


def decode_api_response(content_type: str | None, result: Any) -> Any:
    """Decode an API response according to the schema content type."""
    if content_type != "application/json":
        return result
    try:
        return json.loads(result)
    except (TypeError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Filesystem API returned invalid JSON: {result!r}") from error


QueryFactory = Callable[
    [Path, dict[str, Any], str],
    APIQueryInterruptible,
]


class FilesystemApiExecutor:
    """Callable adapter from typed-tool requests to the shared FIFO API."""

    def __init__(
        self,
        api_mount_point: Path,
        session_id_prefix: str,
        timeout_seconds: float = DEFAULT_QUERY_TIMEOUT_SECONDS,
        query_factory: QueryFactory = create_api_query,
    ) -> None:
        self.api_mount_point = Path(api_mount_point)
        self.session_id_prefix = session_id_prefix
        self.timeout_seconds = timeout_seconds
        self.query_factory = query_factory

    def _wait_for_result(self, client, session_id: str, timeout: float) -> Any:
        cycles = max(1, int(timeout / 0.1))
        status, result, _ = client.wait_result(
            timeout,
            session_id,
            0.1,
            cycles,
            False,
        )
        if not status:
            raise RuntimeError(
                f"Filesystem API result timed out for session {session_id!r}"
            )
        return result

    def __call__(
        self,
        *,
        api_schema: dict[str, Any],
        arguments: dict[str, str],
    ) -> Any:
        query = api_schema["Query"]
        content_type = api_schema.get("Content-Type")
        session_id = create_session_id(self.session_id_prefix)
        client = self.query_factory(self.api_mount_point, api_schema, session_id)
        if not client.is_valid():
            raise RuntimeError(f"Filesystem API query is not ready: {query}")

        status, remaining = client.execute(
            self.timeout_seconds,
            request_arguments(session_id, arguments),
        )
        if not status:
            raise RuntimeError(
                f"Filesystem API request timed out for query {query!r}"
            )

        result = self._wait_for_result(client, session_id, remaining)
        return decode_api_response(content_type, result)
