#!/usr/bin/env python3
"""A one-request stand-in for Sentry's ingest, so CI can run the action for real.

Returns once the port is bound, then a child writes the request body to argv[1].
"""

from __future__ import annotations

import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PORT = 8931


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers["Content-Length"])
        Path(sys.argv[1]).write_bytes(self.rfile.read(length))
        self.send_response(200)
        self.end_headers()


def main() -> None:
    server = HTTPServer(("127.0.0.1", PORT), Handler)
    if os.fork():
        os._exit(0)
    # The step waits on these pipes, so the child lets go of them.
    devnull = os.open(os.devnull, os.O_RDWR)
    for stream in (0, 1, 2):
        os.dup2(devnull, stream)
    server.timeout = 300
    server.handle_request()


if __name__ == "__main__":
    main()
