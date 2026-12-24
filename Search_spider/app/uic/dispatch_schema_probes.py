"""Reuse structural probes during one synchronous, locked dispatch transaction."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from threading import get_ident


@dataclass
class _DispatchScope:
    repository: object
    connection: object
    results: dict = field(default_factory=dict)
    active: bool = True
    thread_id: int = field(default_factory=get_ident)


_active = ContextVar('uic_dispatch_schema_probes', default=None)


@contextmanager
def locked_dispatch_schema(repository, connection):
    scope = _DispatchScope(repository, connection)
    token = _active.set(scope)
    try:
        yield
    finally:
        # Copied contexts share this object even after the original token resets.
        scope.active = False
        scope.results.clear()
        _active.reset(token)


def dispatch_schema_probe(probe):
    @wraps(probe)
    def checked(owner):
        scope = _active.get()
        source = getattr(owner, 'repository', owner)
        if scope is None or not scope.active or scope.thread_id != get_ident():
            return probe(owner)
        if source is not scope.repository and source is not scope.connection:
            return probe(owner)
        if getattr(owner, 'preview_reads', None) is not None:
            return probe(owner)
        if probe not in scope.results:
            scope.results[probe] = probe(owner)
        return scope.results[probe]
    return checked
