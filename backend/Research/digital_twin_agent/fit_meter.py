"""Count numerical fits within one call, including its concurrent preview workers."""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

_active = ContextVar("active_fit_counter", default=None)


@contextmanager
def count_fits():
    calls = []
    token = _active.set(calls)
    try:
        yield calls
    finally:
        _active.reset(token)


def metered(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        calls = _active.get()
        if calls is not None:
            calls.append(fn.__name__)
        return fn(*args, **kwargs)

    return wrapper
