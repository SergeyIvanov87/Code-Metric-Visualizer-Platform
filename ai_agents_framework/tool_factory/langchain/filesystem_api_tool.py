"""Create LangChain tools from typed filesystem API schemas."""

from pathlib import Path
from typing import Any

from jsonschema.exceptions import SchemaError
from jsonschema.validators import validator_for
from langchain.tools import tool

from tool_factory.common.file_system_api_executor import (
    DEFAULT_QUERY_TIMEOUT_SECONDS,
    FilesystemApiExecutor,
    load_api_schema,
    serialize_argument,
)
from tool_factory.common.json_utils import jsonify_if_needed


def description_from_api_schema(api_schema: dict[str, Any]) -> str:
    description = api_schema.get("Description", {})

    return "\n\n".join(text for text in description.values() if text)


def params_schema_from_api_schema(api_schema: dict[str, Any]) -> dict[str, Any]:
    """Extract and validate the JSON Schema used for tool arguments."""
    for field in ("Method", "Query", "Params", "ParamsSchema"):
        if field not in api_schema:
            raise ValueError(f"Filesystem API schema is missing {field!r}")

    params_schema = api_schema["ParamsSchema"]
    if not isinstance(params_schema, dict):
        raise SchemaError("ParamsSchema must be a JSON Schema object")
    validator_for(params_schema).check_schema(params_schema)
    return params_schema


def response_error(response: Any) -> str | None:
    """Return the provider error message when a JSON response reports failure."""
    if not isinstance(response, dict):
        return None
    error_code = response.get("error_code")
    if error_code in (None, 0, "0"):
        return None
    return str(response.get("error_msg") or f"error code {error_code}")


def response_to_tool_result(response: Any) -> tuple[str, Any]:
    """Convert a filesystem API response to LangChain content and artifact."""
    if error := response_error(response):
        raise RuntimeError(error)
    return jsonify_if_needed(response), response


def create_filesystem_api_tool(
    schema_path: Path,
    api_mount_point: Path,
    session_id_prefix: str,
    timeout_seconds: float = DEFAULT_QUERY_TIMEOUT_SECONDS,
):
    schema_path = Path(schema_path)
    api_schema = load_api_schema(schema_path)
    input_schema = params_schema_from_api_schema(api_schema)
    description = description_from_api_schema(api_schema)
    execute_api = FilesystemApiExecutor(
        api_mount_point=api_mount_point,
        session_id_prefix=session_id_prefix,
        timeout_seconds=timeout_seconds,
    )

    name = schema_path.stem

    def invoke_filesystem_api(**arguments):
        """Generated filesystem API tool."""
        response = execute_api(
            api_schema=api_schema,
            arguments={
                key: serialize_argument(value)
                for key, value in arguments.items()
            },
        )

        return response_to_tool_result(response)

    return tool(
        name,
        description=description,
        args_schema=input_schema,
        response_format="content_and_artifact",
    )(invoke_filesystem_api)
