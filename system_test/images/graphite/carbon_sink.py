#!/usr/bin/env python3

"""Minimal carbon (Graphite) plaintext sink for the ksiemgowy system test.

ksiemgowy's ``homepage_updater.upload_value_to_graphite`` opens a plain TCP
socket, sends a single ``metric value timestamp\\n`` line and immediately
closes the connection - one connection per metric. It also swallows
``ConnectionRefusedError`` and timeouts, so an absent server would make the
assertions pass vacuously; something therefore has to actually be listening
and recording what arrives.

This is a recorder, not a validator: every non-empty line is appended to the
log file verbatim, so that the test suite - and not this server - decides what
is correct. The log lives on a volume shared with the tests container, hence
the flush + fsync after every line.

Stdlib only, no third-party dependencies.
"""

import logging
import os
import signal
import socketserver
import sys
import threading
import types
from typing import Optional


LOGGER = logging.getLogger("carbon_sink")

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 2003
DEFAULT_LOG_PATH = "/shared/graphite.log"

# Bytes per recv(). Carbon lines are tiny; this only bounds the syscall size.
READ_CHUNK_SIZE = 65536


class LineRecorder:
    """Appends received lines to the log file, one line at a time.

    Append mode means a restart of the daemon keeps whatever earlier runs
    recorded. Each line is flushed and fsynced so that a reader in another
    container sees it without waiting for the writer to exit, and a lock
    serialises the concurrent connection threads.
    """

    def __init__(self, log_path: str) -> None:
        self._lock = threading.Lock()
        parent = os.path.dirname(log_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        # Line buffering plus an explicit fsync: belt and braces, because the
        # tests container polls this file over a shared volume.
        self._log_file = open(  # pylint: disable=consider-using-with
            log_path, "a", buffering=1, encoding="utf8"
        )

    def record(self, line: str) -> None:
        """Writes a single line to the log, stdout and the container logs."""
        with self._lock:
            self._log_file.write(line + "\n")
            self._log_file.flush()
            os.fsync(self._log_file.fileno())
        LOGGER.info("recorded: %s", line)

    def close(self) -> None:
        """Closes the log file."""
        with self._lock:
            self._log_file.close()


class CarbonHandler(socketserver.StreamRequestHandler):
    """Reads a short-lived connection to EOF and records every line in it."""

    def handle(self) -> None:
        LOGGER.debug("connection from %s", self.client_address)
        recorder: LineRecorder = self.server.recorder  # type: ignore
        pending = b""
        while True:
            try:
                chunk = self.connection.recv(READ_CHUNK_SIZE)
            except OSError as err:
                LOGGER.warning(
                    "read from %s failed: %s", self.client_address, err
                )
                break
            if not chunk:
                break
            pending += chunk
            *complete, pending = pending.split(b"\n")
            for raw_line in complete:
                self._record(recorder, raw_line)
        # A client that closes without a trailing newline still gets recorded.
        self._record(recorder, pending)
        LOGGER.debug("connection from %s closed", self.client_address)

    @staticmethod
    def _record(recorder: LineRecorder, raw_line: bytes) -> None:
        """Records one line unless it is blank. Nothing else is validated."""
        line = raw_line.decode("utf8", errors="replace").rstrip("\r")
        if not line.strip():
            return
        recorder.record(line)


class CarbonServer(socketserver.ThreadingTCPServer):
    """Threaded so that the sequential short-lived connections ksiemgowy makes
    never queue behind one another."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, handler, recorder: LineRecorder) -> None:
        self.recorder = recorder
        super().__init__(address, handler)


def env_str(name: str, default: str) -> str:
    """Reads a string setting from the environment, logging the value used."""
    value = os.environ.get(name)
    if value is None or value == "":
        LOGGER.info("%s not set, defaulting to %r", name, default)
        return default
    LOGGER.info("%s=%r", name, value)
    return value


def env_int(name: str, default: int) -> int:
    """Reads an integer setting from the environment, logging the value."""
    return int(env_str(name, str(default)))


def main() -> int:
    """Serves until SIGTERM/SIGINT, then shuts down and closes the log."""
    logging.basicConfig(
        stream=sys.stdout,
        level=os.environ.get("CARBON_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    host = env_str("CARBON_HOST", DEFAULT_HOST)
    port = env_int("CARBON_PORT", DEFAULT_PORT)
    log_path = env_str("CARBON_LOG_PATH", DEFAULT_LOG_PATH)

    recorder = LineRecorder(log_path)
    server = CarbonServer((host, port), CarbonHandler, recorder)

    def on_signal(
        signum: int, _frame: Optional[types.FrameType]
    ) -> None:  # pragma: no cover - signal path
        LOGGER.info("got signal %s, shutting down", signum)
        # shutdown() blocks until serve_forever() returns, so it must not be
        # called from the thread that is inside serve_forever().
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    LOGGER.info(
        "carbon sink listening on %s:%d, appending to %s", host, port, log_path
    )
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()
        recorder.close()
    LOGGER.info("carbon sink stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
