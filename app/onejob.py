"""Run jobs one at a time in a worker process, and survive the worker dying.

A huge or broken mesh can take its worker down (out of memory: the system kills it). Python's process pool is
unusable after that, so every job after it would fail too. Here only the job that did it fails: the next one gets a
fresh worker. A job that runs over its time is stopped the same way.
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import TimeoutError as JobTimeout
from concurrent.futures.process import BrokenProcessPool
from multiprocessing import get_context
from typing import Any, Callable


class ReaderCrashed(Exception):
    """The worker reading this file died, or took too long and was stopped."""


class OneJob:
    def __init__(self, initializer: Callable[[], None] | None = None):
        self._init = initializer
        self._pool: ProcessPoolExecutor | None = None

    def __enter__(self) -> "OneJob":
        return self

    def __exit__(self, *_exc) -> bool:
        if self._pool:
            self._pool.shutdown(wait=True, cancel_futures=True)
            self._pool = None
        return False

    def run(self, fn: Callable, *args, timeout: float | None = None) -> Any:
        """fn(*args) in the worker. Its own exceptions come through; ReaderCrashed when the worker died."""
        if self._pool is None:       # spawn, not fork: the web server has threads running
            self._pool = ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn"), initializer=self._init)
        try:
            return self._pool.submit(fn, *args).result(timeout=timeout)
        except BrokenProcessPool:
            self._drop()
            raise ReaderCrashed("reading it crashed, most likely out of memory") from None
        except JobTimeout:
            self._drop()
            raise ReaderCrashed(f"reading it took over {round((timeout or 0) / 60)} minutes") from None

    def _drop(self) -> None:
        pool, self._pool = self._pool, None
        if pool is None:
            return
        for p in list((getattr(pool, "_processes", None) or {}).values()):
            p.kill()                 # a stuck job would otherwise run on
        pool.shutdown(wait=False, cancel_futures=True)
