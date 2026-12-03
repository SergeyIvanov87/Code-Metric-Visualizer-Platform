"""JSON conversion helpers shared by tool-factory integrations."""

import json
from typing import Any


def jsonify_if_needed(value: Any) -> str:
    """Return strings unchanged and JSON-encode every other value."""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)
