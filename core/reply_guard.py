"""Coordinate outgoing replies across the polling and patrol workers."""

from threading import Lock

_lock = Lock()
_pending: set[int] = set()


def claim_reply(db, target: int) -> bool:
    with _lock:
        if target in _pending:
            return False
        lookup = getattr(db, 'has_comment_reply_attempt', None)
        if lookup is not None and lookup(target) is True:
            return False
        _pending.add(target)
        return True


def release_reply(target: int) -> None:
    with _lock:
        _pending.discard(target)
