"""Functional coverage for LangChain tools backed by filesystem APIs."""

import json
import os
from pathlib import Path

from langchain.messages import ToolMessage
import pytest

import filesystem_utils
from settings import Settings
from tool_factory.langchain import create_filesystem_api_tool
from utils import get_api_queries


global_settings = Settings()
API_SCHEMA_DIR = Path(os.environ["API_SCHEMA_DIR"])
testdata = list(
    get_api_queries(API_SCHEMA_DIR, global_settings.domain_name_api_entry).items()
)

TOOL_ARGUMENTS = {
    "rag_search": {
        "search": "factory functional test",
        "count": 2,
    },
}

STUB_RESPONSES = {
    "rag_search": {
        "error_code": 0,
        "error_msg": "success",
        "documents": [
            {
                "collection": "functional-tests",
                "id": "stub-document",
                "score": 0.125,
                "content": "Response produced by the generated stub executor.",
            }
        ],
    },
}


def json_value_or_text(value):
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return value


def expected_arguments(query, overrides):
    arguments = {
        name: json_value_or_text(value)
        for name, value in query["Params"].items()
    }
    arguments.update(overrides)
    return arguments


def create_stub_executor(generated_api_path: Path, response: dict) -> Path:
    response_literal = repr(json.dumps(response))
    return Path(
        filesystem_utils.create_executable_file(
            [str(generated_api_path)],
            "req_cmd.sh",
            [
                "#!/usr/bin/env bash\n",
                "set -euo pipefail\n",
                'request_log="$(dirname "$0")/stub_request.json"\n',
                'python3 - "${request_log}" "$@" <<\'PY\'\n',
                "import json\n",
                "from pathlib import Path\n",
                "import sys\n",
                f"response = json.loads({response_literal})\n",
                "raw_arguments = sys.argv[2:]\n",
                "if len(raw_arguments) % 2:\n",
                "    raise SystemExit(f'Expected name/value pairs: {raw_arguments!r}')\n",
                "received_arguments = {}\n",
                "for index in range(0, len(raw_arguments), 2):\n",
                "    name = raw_arguments[index]\n",
                "    raw_value = raw_arguments[index + 1]\n",
                "    try:\n",
                "        value = json.loads(raw_value)\n",
                "    except json.JSONDecodeError:\n",
                "        value = raw_value\n",
                "    received_arguments[name] = value\n",
                "Path(sys.argv[1]).write_text(\n",
                "    json.dumps(received_arguments), encoding='utf-8'\n",
                ")\n",
                "response['received_arguments'] = received_arguments\n",
                "print(json.dumps(response))\n",
                "PY\n",
            ],
        )
    )


@pytest.mark.parametrize("name,query", testdata)
def test_filesystem_api_tools(name, query, run_around_tests):
    assert name in TOOL_ARGUMENTS, f"Missing tool arguments for {name}"
    assert name in STUB_RESPONSES, f"Missing stub response for {name}"

    generated_api_path = run_around_tests
    create_stub_executor(generated_api_path, STUB_RESPONSES[name])

    schema_path = API_SCHEMA_DIR / f"{name}.json"
    generated_tool = create_filesystem_api_tool(
        schema_path,
        api_mount_point=Path(global_settings.api_dir),
        session_id_prefix="functional-test",
        timeout_seconds=10,
    )
    tool_message = generated_tool.invoke(
        {
            "type": "tool_call",
            "id": f"{name}-functional-test",
            "name": name,
            "args": TOOL_ARGUMENTS[name],
        }
    )

    received_arguments = expected_arguments(query, TOOL_ARGUMENTS[name])
    expected_response = {
        **STUB_RESPONSES[name],
        "received_arguments": received_arguments,
    }
    request_log = generated_api_path / "stub_request.json"

    assert generated_tool.name == name
    assert isinstance(tool_message, ToolMessage)
    assert tool_message.status == "success"
    assert json.loads(tool_message.content) == expected_response
    assert tool_message.artifact == expected_response
    assert request_log.is_file()
    assert json.loads(request_log.read_text(encoding="utf-8")) == received_arguments
