"""Bind a read-only service graph to one worker-owned database connection."""
from __future__ import annotations

import copy
from contextlib import nullcontext

from .repository import SQLiteUICRepository


def private_read_service(source, repository, memo=None):
    """Copy service collaborators without constructing them or touching data."""
    if isinstance(source, SQLiteUICRepository):
        return repository
    memo = {} if memo is None else memo
    if id(source) in memo:
        return memo[id(source)]
    attributes = getattr(source, '__dict__', {})
    if 'repository' not in attributes:
        return source
    private = copy.copy(source)
    memo[id(source)] = private
    private.repository = repository
    for name, value in attributes.items():
        if name != 'repository' and 'repository' in getattr(value, '__dict__', {}):
            setattr(private, name, private_read_service(value, repository, memo))
    return private


def run_private_read(repository, source, identity, token, operation, *, authenticated=True):
    # These are connection-local settings, never global database configuration.
    if isinstance(repository, SQLiteUICRepository) and getattr(repository, 'backend_name', 'sqlite') == 'mariadb':
        repository._connection.execute('SET SESSION TRANSACTION READ ONLY')
    elif isinstance(repository, SQLiteUICRepository):
        repository._connection.execute('PRAGMA query_only=ON')
    memo = {}
    private = private_read_service(source, repository, memo)
    with (repository.consistent_read_transaction() if hasattr(repository, 'consistent_read_transaction') else nullcontext()):
        actor = private_read_service(identity, repository, memo).authenticate(token) if authenticated else None
        return operation(private, actor)
