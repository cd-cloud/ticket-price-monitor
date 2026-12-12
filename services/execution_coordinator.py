from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any, Iterator


class ExecutionLease:
    """Idempotent admission token that can be handed from a dispatcher thread to a worker."""

    def __init__(self, coordinator: ExecutionCoordinator, owner: str) -> None:
        self._coordinator = coordinator
        self.owner = owner
        self._released = False

    @property
    def active(self) -> bool:
        return not self._released

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._coordinator._release_lease(self)

    def __enter__(self) -> ExecutionLease:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.release()


class ExecutionCoordinator:
    """Single admission gate for queries, tail runs, experiments and profile maintenance.

    Implements the threading.Lock protocol so services and tests sharing a raw
    lock continue to interoperate while application code uses explicit leases.
    """

    def __init__(self, lock: Any | None = None) -> None:
        self._lock = lock if lock is not None else threading.Lock()
        self._guard = threading.Lock()
        self._lease: ExecutionLease | None = None
        self._raw_holds = 0

    @classmethod
    def wrap(cls, lock_or_coordinator: Any) -> ExecutionCoordinator:
        if isinstance(lock_or_coordinator, cls):
            return lock_or_coordinator
        return cls(lock=lock_or_coordinator)

    @property
    def lock(self) -> Any:
        return self._lock

    def locked(self) -> bool:
        return bool(self._lock.locked())

    def is_busy(self) -> bool:
        return self.locked()

    def active_owner(self) -> str | None:
        with self._guard:
            if self._lease is not None:
                return self._lease.owner
            if self._raw_holds > 0:
                return "service"
        return "external" if self.locked() else None

    def try_acquire(self, owner: str) -> ExecutionLease | None:
        with self._guard:
            if not self._lock.acquire(blocking=False):
                return None
            lease = ExecutionLease(self, owner)
            self._lease = lease
            return lease

    def release_current_lease(self) -> bool:
        with self._guard:
            lease = self._lease
        if lease is None:
            return False
        lease.release()
        return True

    def _release_lease(self, lease: ExecutionLease) -> None:
        with self._guard:
            if self._lease is lease:
                self._lease = None
                self._lock.release()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        acquired = (
            self._lock.acquire(blocking=blocking)
            if timeout < 0
            else self._lock.acquire(blocking=blocking, timeout=timeout)
        )
        if acquired:
            with self._guard:
                self._raw_holds += 1
        return acquired

    def release(self) -> None:
        with self._guard:
            if self._raw_holds > 0:
                self._raw_holds -= 1
        self._lock.release()

    @contextmanager
    def admit(self, owner: str, lease: ExecutionLease | None = None) -> Iterator[ExecutionLease | None]:
        if lease is not None:
            yield lease if lease.active else None
            return
        acquired = self.try_acquire(owner)
        if acquired is None:
            yield None
            return
        with acquired:
            yield acquired
