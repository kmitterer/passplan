"""Runs an application under uvicorn with graceful shutdown (REQ-903, design.md §10.1).

On SIGTERM (or SIGINT):

1. ``/readyz`` turns 503 at once; every other request is still served;
2. the server keeps accepting connections and serving requests for ``SHUTDOWN_DRAIN_S``
   (uvicorn's lame-duck period), so callers see from ``/readyz`` that it is going;
3. it stops accepting connections and lets the requests in flight finish, for at most
   ``SHUTDOWN_TIMEOUT_S``;
4. the components stop (consumers, producers, pools), the log queue is flushed, and the
   process exits 0.

A second signal skips the drain.
"""

from __future__ import annotations

import contextlib
import logging
import signal
import threading
from collections.abc import Generator
from types import FrameType

import uvicorn
from fastapi import FastAPI
from uvicorn.server import HANDLED_SIGNALS

from service_kit.logs import configure_logging, stop_logging
from service_kit.runtime import ServiceRuntime

log = logging.getLogger(__name__)


class GracefulServer(uvicorn.Server):
    """uvicorn, told about SIGTERM through the runtime, and exiting 0 after it."""

    def __init__(self, config: uvicorn.Config, runtime: ServiceRuntime) -> None:
        super().__init__(config)
        self.runtime = runtime

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        # uvicorn re-raises the captured signal after shutting down, which would end the
        # process with 143 instead of 0. Install the handlers without that.
        if threading.current_thread() is not threading.main_thread():
            yield
            return
        original = {sig: signal.signal(sig, self.handle_exit) for sig in HANDLED_SIGNALS}
        try:
            yield
        finally:
            for sig, handler in original.items():
                signal.signal(sig, handler)

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        if self.should_exit:
            # Second signal: skip the drain.
            self.force_exit = True
            return
        self.runtime.begin_shutdown()
        self.should_exit = True


def serve(app: FastAPI) -> None:
    """Configure logging, run the app on ``HTTP_PORT`` and return after a clean shutdown."""
    runtime: ServiceRuntime = app.state.runtime
    settings = runtime.settings
    configure_logging(
        service_name=settings.service_name,
        service_version=settings.service_version,
        environment=settings.environment,
        level=settings.log_level,
        sim_time=runtime.clock.try_now,
    )
    config = uvicorn.Config(
        app,
        host=settings.http_host,
        port=settings.http_port,
        log_config=None,
        access_log=False,
        lifespan="on",
        proxy_headers=False,
        server_header=False,
        timeout_lame_duck=settings.shutdown_drain_s,
        timeout_graceful_shutdown=settings.shutdown_timeout_s,
    )
    try:
        GracefulServer(config, runtime).run()
    finally:
        stop_logging()
