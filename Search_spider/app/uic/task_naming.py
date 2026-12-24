"""ReconFlow presentation names; never used as task identity or downstream input."""
from .service import UICError


def normalize_task_name(value) -> str:
    if not isinstance(value, str):
        raise UICError(status=400, code="TASK_NAME_INVALID", message="Task name must be a string of at most 200 characters")
    name = value.strip()
    if len(name) > 200:
        raise UICError(status=400, code="TASK_NAME_INVALID", message="Task name must be a string of at most 200 characters")
    return name
