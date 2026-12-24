"""Object-only reads of stored task parameters, without rewriting legacy JSON."""
import json
from typing import Any


def read_task_parameters(raw_json: str | None) -> dict[str, Any]:
    try:
        parameters = json.loads(raw_json or "")
    except (TypeError, ValueError):
        return {}
    return parameters if isinstance(parameters, dict) else {}
