"""Background work for live previews: only the newest request matters.

While a slider is dragged, requests arrive faster than they can be processed. A debounce timer
(wait until the user pauses) makes the preview freeze while dragging; processing on the UI thread
makes the slider stutter. This runs one job at a time on a worker thread and, whenever it finishes,
starts only the *latest* request that arrived meanwhile, so the preview follows the slider
continuously and the UI thread never blocks."""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from .util import keep, release


class _Sig(QObject):
    done = Signal(object, object)      # token, result (or Exception)


class _Job(QRunnable):
    def __init__(self, fn: Callable[[], Any], token: Any):
        super().__init__()
        self.fn, self.token = fn, token
        self.sig = _Sig()

    def run(self):
        try:
            res = self.fn()
        except Exception as exc:       # pragma: no cover - surfaced to the caller
            res = exc
        try:
            self.sig.done.emit(self.token, res)
        except RuntimeError:
            pass                       # window closed meanwhile


class LatestWorker(QObject):
    """submit(fn, token) -> `result(token, value)` is emitted for jobs that were not superseded."""

    result = Signal(object, object)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._pending: tuple[Callable[[], Any], Any] | None = None
        self._busy = False
        self._closed = False

    def submit(self, fn: Callable[[], Any], token: Any = None) -> None:
        self._pending = (fn, token)
        if not self._busy:
            self._next()

    def close(self) -> None:
        self._closed = True
        self._pending = None

    def _next(self) -> None:
        if self._pending is None or self._closed:
            return
        fn, token = self._pending
        self._pending = None
        self._busy = True
        job = _Job(fn, token)
        job.sig.done.connect(lambda t, r, j=job: (release(j), self._finished(t, r)))
        # the shared pool, not one of our own: closing a window must not wait for a running job
        QThreadPool.globalInstance().start(keep(job))

    def _finished(self, token: Any, res: Any) -> None:
        self._busy = False
        if self._closed:
            return
        # Always show what finished, even if a newer request is already waiting: during a long drag
        # that is what keeps the preview moving. (Requests that were replaced before they started
        # are never processed at all.)
        if not isinstance(res, Exception):
            self.result.emit(token, res)
        self._next()
