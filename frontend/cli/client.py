"""WireClient: a dumb-pipe client for the CLI wire transport (SSE GET + /inbound POST).

Stdlib ONLY (urllib.request, queue, json, threading). This module must NEVER import
backend/ or engine/ -- it is the CLI source of truth for the wire transport and stays a
plain pipe: it opens HTTP endpoints and parses SSE frames, with no dependency on the
game's domain code.

Behaviour notes (pinned by the U1 brief):

- start() opens GET {base_url}/sse/{conn_id} and spawns a daemon SSE reader thread. It MUST be
  called before any send() -- the server drops frames pushed for a connection whose SSE stream is
  not open.
- next_frame() pulls frames from an UNBOUNDED queue with a timeout (None = block indefinitely).
  Malformed frames are skipped INSIDE the reader thread; next_frame never returns junk.
- A stream end (server shutdown, disconnect, EOF, or any reader-side error) enqueues a private
  sentinel which next_frame() translates into StreamEndedError. The ended flag is sticky: once
  the stream has ended, every subsequent next_frame() raises StreamEndedError.
- send() is a plain POST with header X-Conn-Id: <conn_id> and a JSON body. It does not inspect the
  (always-empty) response body. A POST after the stream has ended is a 400: teardown deletes the
  connection record, so the conn_id is unknown and the server rejects it (connection-registry.md
  3.6) -- send() raises TransportError("HTTP 400: ...").

All failures are subclasses of WireClientError. TransportError (transport failure) and
StreamEndedError (stream over) are SIBLINGS, never mixed -- catch WireClientError for both.
"""

from __future__ import annotations

import http.client
import json
import queue
import socket
import threading
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

__all__ = ["StreamEndedError", "TransportError", "WireClient", "WireClientError"]

# Private sentinel queued by the reader thread when the SSE stream ends. It is consumed by
# next_frame() as an exception (never returned), and is never re-enqueued.
_STREAM_END = object()


def _http_error_detail(exc: HTTPError) -> str:
    """Best-effort detail for an HTTPError: the server's response body (the wire server replies
    with JSON {"error": ...}) when readable, else the HTTP reason phrase. Never raises."""
    try:
        body = exc.fp.read().decode("utf-8", errors="replace") if exc.fp is not None else ""
    except (OSError, http.client.HTTPException, AttributeError):
        body = ""
    return body or exc.reason


class WireClientError(Exception):
    """Base class for all WireClient failures."""


class TransportError(WireClientError):
    """HTTP transport failure: connection refused, non-200 response, URLError, etc."""


class StreamEndedError(WireClientError):
    """The SSE stream ended (server shutdown / disconnect). NOT a transport error:
    U4 must distinguish this condition (stream over) from TransportError (send failed)."""


class WireClient:
    """Dumb-pipe wire client: open the SSE stream, POST frames, pull parsed frames back."""

    def __init__(self, base_url: str, conn_id: str, *, timeout: float = 10.0) -> None:
        if not base_url or not conn_id:
            raise ValueError("base_url and conn_id must be non-empty strings")
        self.base_url = base_url
        self.conn_id = conn_id
        # Socket timeout in seconds, applied to POSTs; the stream open has no socket timeout
        # (a long-lived idle stream must not be killed by it).
        self.timeout = timeout
        self._response = None
        self._queue: queue.Queue = queue.Queue()
        self._reader_thread: threading.Thread | None = None
        self._closed = False
        self._ended = False

    def start(self) -> None:
        """Open GET {base_url}/sse/{conn_id} and spawn the daemon SSE reader thread.

        Raises TransportError on URLError/connection-refused or non-200 status (e.g. 409, whose
        message contains the status code and the server's error text). MUST be called before
        send().
        """
        url = f"{self.base_url}/sse/{self.conn_id}"
        request = Request(url, headers={"Accept": "text/event-stream"})
        try:
            response = urlopen(request, timeout=None)
        except HTTPError as exc:
            raise TransportError(f"HTTP {exc.code}: {_http_error_detail(exc)}") from exc
        except URLError as exc:
            raise TransportError(str(exc)) from exc

        self._response = response
        self._reader_thread = threading.Thread(
            name="wire-client-sse-reader",
            target=self._run_reader,
            daemon=True,
        )
        self._reader_thread.start()

    def send(self, frame: dict) -> None:
        """POST {base_url}/inbound with header X-Conn-Id: <conn_id>, body = json.dumps(frame) (utf-8).

        Does not inspect the (empty) response body. Raises TransportError on URLError or
        non-200 status. The method always sets X-Conn-Id (a missing header cannot occur here),
        but an UNKNOWN conn_id (e.g. after teardown deleted the record) is a realistic 400 ->
        TransportError("HTTP 400: ...").
        """
        url = f"{self.base_url}/inbound"
        body = json.dumps(frame).encode("utf-8")
        request = Request(
            url,
            data=body,
            headers={"X-Conn-Id": self.conn_id, "Content-Type": "application/json"},
            method="POST",
        )
        try:
            urlopen(request, timeout=self.timeout)
        except HTTPError as exc:
            raise TransportError(f"HTTP {exc.code}: {_http_error_detail(exc)}") from exc
        except URLError as exc:
            raise TransportError(str(exc)) from exc

    def next_frame(self, timeout: float | None = None) -> dict:
        """Pull the next parsed frame (dict) from the reader thread's queue.

        Blocks up to `timeout` seconds; raises built-in TimeoutError if none arrives. Raises
        StreamEndedError if the stream ended; once ended, every subsequent next_frame() raises
        StreamEndedError too. Malformed frames never reach this method.
        """
        if self._ended:
            raise StreamEndedError("SSE stream has ended")
        try:
            item = self._queue.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError(
                f"no frame within {timeout} seconds"
            ) from None
        if item is _STREAM_END:
            self._ended = True
            raise StreamEndedError("SSE stream has ended")
        return item

    def close(self) -> None:
        """Idempotent. Shuts the SSE socket down (unblocking the reader thread), joins the reader
        thread (timeout ~2 s), closes the response, marks the client closed. Does NOT raise.

        Order matters: calling response.close() while the reader thread is blocked in readline()
        deadlocks (the buffered close waits on the in-progress read). Shutting the socket down
        first wakes the blocked read; the reader then exits via its exception path and enqueues
        the stream-end sentinel, so the join succeeds and closing the response is safe."""
        self._closed = True
        response = self._response
        if response is not None:
            # Wake the blocked reader: shut the underlying socket down. HTTPResponse.fp is a
            # BufferedReader over socket.SocketIO whose ._sock is the live socket.
            try:
                response.fp.raw._sock.shutdown(socket.SHUT_RDWR)
            except (AttributeError, OSError):
                pass
            if self._reader_thread is not None:
                self._reader_thread.join(timeout=2)
            try:
                response.close()
            except (OSError, http.client.HTTPException):
                # Best-effort: close() must never propagate to the caller.
                pass
            self._response = None

    def _run_reader(self) -> None:
        """Daemon SSE reader: reads the stream opened by start() (self._response). The reader
        NEVER opens its own connection -- a second concurrent stream for the same conn_id gets
        HTTP 409 from the server. Parses frames per SSE line rules, queues parsed dicts, and
        enqueues the stream-end sentinel on end (or on any reader-side failure).

        The reader must never die with an unhandled traceback: every failure path ends as a
        sentinel on the queue.
        """
        response = self._response
        if response is None:  # start() failed or was never called; nothing to read.
            self._queue.put(_STREAM_END)
            return
        data_lines: list[str] = []
        try:
            while True:
                raw = response.readline()
                if not raw:
                    break  # Stream end: EOF / connection closed by the server.
                # readline() includes the line terminator; strip ONE trailing terminator so the
                # blank-line frame-boundary check below works (SSE terminators: \n, \r\n, or \r).
                line = raw.decode("utf-8", errors="replace")
                line = line.removesuffix("\n")
                line = line.removesuffix("\r")
                if line.startswith("data:"):
                    # Strip the "data:" prefix, then ONE optional leading space (exact SSE rule).
                    stripped = line.removeprefix("data:")
                    if stripped.startswith(" "):
                        stripped = stripped.removeprefix(" ")
                    data_lines.append(stripped)
                elif line == "":
                    # Frame boundary: an empty line ends the current event. If this event
                    # accumulated at least one data line, parse it; otherwise ignore it.
                    if data_lines:
                        self._enqueue_data(data_lines)
                        data_lines = []
                else:
                    # Anything else (event:, id:, retry:, comment, ...): ignore.
                    pass
        except (OSError, http.client.IncompleteRead, http.client.RemoteDisconnected):
            # Any other reader-side failure (socket reset, connection closed under us, e.g. by
            # close()) is treated as stream end -- the reader must never die unhandled.
            pass
        finally:
            # Single sentinel path for every exit (EOF, error, or close()).
            self._queue.put(_STREAM_END)

    def _enqueue_data(self, data_lines: list[str]) -> None:
        """Parse a completed event's data lines into one frame dict, skipping malformed frames.

        The payload is joined per SSE convention with newlines, then json.loads()'d. A JSONDecodeError,
        a non-dict result, or any other parse problem SKIPS the frame entirely (does not enqueue,
        does not crash) while keeping the reader alive.
        """
        payload = "\n".join(data_lines)
        try:
            parsed = json.loads(payload)
        except (json.JSONDecodeError, ValueError):
            return
        if not isinstance(parsed, dict):
            return
        self._queue.put(parsed)
