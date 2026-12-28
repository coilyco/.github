#!/usr/bin/env python3
"""Probe every home-served public name from outside every home network. Stdlib only.

Runs on a GitHub-hosted runner and in an off-site CronJob (COI-6093). Both resolve
through public DNS, because a probe inside the LAN reads green while visitors time out.
A name that resolves to a non-public address, or fails every try, alerts Sentry through
alert_sentry.py, tagged alert=true. Contract: docs/outside-probe.md.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import os
import re
import socket
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
# The reporter is the org's one copy. The second path is a flat copy beside this file.
sys.path[:0] = [str(HERE), str(HERE.parent / "actions" / "alert-sentry")]
import alert_sentry  # noqa: E402

NAMES = HERE / "names.txt"
HOSTNAME = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
TRIES = 3
PAUSE = 5.0
TIMEOUT = 10
READERS = 8
# More failing names than this is one outage, so it is one event and not a Slack storm.
SEPARATE_ALERTS = 5

MCP_INIT = json.dumps(
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "outside-probe", "version": "0"},
        },
    }
)
MCP_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}

# A health endpoint must answer 200, any other name only has to answer. The game server
# name eco.coilysiren.me serves plain HTTP on 3001 and not 443 (COI-6186).
STRICT: dict[str, tuple[str, str, str | None, dict[str, str], int | None]] = {
    "eco.coilyco.ai": ("GET", "/healthz", None, {}, None),
    "eco.coilysiren.me": ("GET", "/info", None, {}, 3001),
    "seed-mcp.coilyco.ai": ("POST", "/mcp", MCP_INIT, MCP_HEADERS, None),
}

Attempt = Callable[[str], tuple[bool, str]]


def resolve(name: str, port: int) -> list[str]:
    return [str(info[4][0]) for info in socket.getaddrinfo(name, port, type=socket.SOCK_STREAM)]


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.partition("%")[0])
    # is_global is false for private, CGNAT, loopback and link-local, mapped v4 too.
    return (getattr(ip, "ipv4_mapped", None) or ip).is_global


def attempt(name: str) -> tuple[bool, str]:
    """One request. The result names the status or the error class, never an address."""
    method, path, body, headers, plain_port = STRICT.get(name, ("GET", "/", None, {}, None))
    # No redirect following, so a 302 to the login page is judged as this name's answer.
    # The default context verifies the certificate chain and the host name.
    if plain_port:
        conn = http.client.HTTPConnection(name, plain_port, timeout=TIMEOUT)
    else:
        conn = http.client.HTTPSConnection(name, timeout=TIMEOUT)
    try:
    # is_global is false for private, CGNAT, loopback and link-local ranges.
        # Only the class is logged, since these logs leave the cluster through Sentry.
        if not all(is_public(address) for address in resolve(name, plain_port or 443)):
            return False, "private"
        conn.request(method, path, body=body, headers=headers)
        status = conn.getresponse().status
    except (OSError, http.client.HTTPException) as exc:
        return False, type(exc).__name__
    finally:
        conn.close()
    # A 5xx here is the ingress answering for a dead backend, which is an outage too.
    return (status == 200 if name in STRICT else status < 500), f"{status} public"


def probe(name: str, check: Attempt = attempt, sleep: Callable[[float], None] = time.sleep) -> tuple[str, bool, str]:
    """Up on the first good try, down only when every try failed."""
    detail = ""
    for number in range(1, TRIES + 1):
        start = time.monotonic()
        ok, detail = check(name)
        print(f"{time.strftime('%H:%M:%SZ', time.gmtime())} {name} try {number}: {detail} {time.monotonic() - start:.2f}s")
        if ok:
            return name, True, detail
        if number < TRIES:
            sleep(PAUSE)
    return name, False, detail


def load_names(extra: str = "", path: Path | None = None) -> list[str]:
    lines = (line.partition("#")[0].strip() for line in (path or NAMES).read_text().splitlines())
    names = [line for line in lines if line] + extra.split()
    bad = [name for name in names if not HOSTNAME.match(name)]
    if bad:
        raise ValueError(f"not a host name: {', '.join(bad)}")
    return sorted(set(names))


def events(down: list[tuple[str, str]], run: str) -> list[dict]:
    tags = {"source": "outside-probe"}
    if len(down) > SEPARATE_ALERTS:
        listing = "\n".join(f"{name}: {detail}" for name, detail in down)
        message = f"outside probe: many home-served names unreachable\n{len(down)} failed\n{listing}\nrun: {run}"
        return [(alert_sentry.base_event(message, ["outside-probe", "many"], tags))]
    return [
        alert_sentry.base_event(
            f"outside probe: {name} unreachable\nlast result: {detail}\nrun: {run}",
            ["outside-probe", name],
            {**tags, "name": name, "result": detail},
        )
        for name, detail in down
    ]


def report(down: list[tuple[str, str]], dsn: str, run: str) -> bool:
    endpoint = alert_sentry.parse_dsn(dsn)
    sent = True
    for event in events(down, run):
        event["environment"] = os.environ.get("PROBE_ENVIRONMENT", "github-hosted")
        sent = alert_sentry.post(event, dsn, endpoint) and sent
    return sent


def main() -> int:
    dsn = os.environ.get("SENTRY_DSN", "").strip()
    # A probe that cannot tell anyone must fail loudly, or it reads green forever.
    if not dsn:
        print("probe failed: SENTRY_DSN is not set", file=sys.stderr)
        return 2
    try:
        names = load_names(os.environ.get("EXTRA_NAMES", ""))
        alert_sentry.parse_dsn(dsn)
    except ValueError as exc:
        print(f"probe failed: {exc}", file=sys.stderr)
        return 2
    with ThreadPoolExecutor(READERS) as pool:
        results = list(pool.map(probe, names))
    down = [(name, detail) for name, ok, detail in results if not ok]
    print(f"{len(results) - len(down)} of {len(results)} names up")
    if not down:
        return 0
    run = alert_sentry.run_url()
    return 0 if report(down, dsn, run) else 1


if __name__ == "__main__":
    raise SystemExit(main())
