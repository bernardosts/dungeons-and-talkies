"""Host bootstrap entrypoint (Unit HB2): run the D&T host-server app over uvicorn.

Run with ``python -m backend.main``. Starts the SSE-deployment app (routes /sse, /inbound, /health) on
env ``DNT_HOST`` (default 0.0.0.0) and ``DNT_PORT`` (default 8000). ASCII only."""

from __future__ import annotations

import os

from uvicorn import Config, Server

from backend.host_server import create_app


def main() -> None:
    """Build the host-server app and serve it via uvicorn on the configured host/port."""
    host = os.environ.get("DNT_HOST", "0.0.0.0")
    port = int(os.environ.get("DNT_PORT", "8000"))
    server = Server(Config(create_app(), host=host, port=port))
    server.run()


if __name__ == "__main__":
    main()
