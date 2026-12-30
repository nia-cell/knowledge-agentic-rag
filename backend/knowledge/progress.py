"""Single-process upload stages. Only the requesting tenant/user can poll a job."""
from contextvars import ContextVar
from threading import Lock
from uuid import UUID

_active = {}
_lock = Lock()
_track = ContextVar("upload_stage", default=None)


def begin(scope, key):
    try:
        job = (scope.tenant, scope.uid, UUID(key))
    except (ValueError, TypeError):
        return None
    with _lock:
        if job in _active:
            return None
        _active[job] = 0
    return _track.set(job)


def stage(step):
    job = _track.get()
    if job:
        with _lock:
            if job in _active:
                _active[job] = step


def finish(token):
    if token is not None:
        with _lock:
            _active.pop(_track.get(), None)
        _track.reset(token)


def read(scope, key):
    with _lock:
        return _active.get((scope.tenant, scope.uid, key))

