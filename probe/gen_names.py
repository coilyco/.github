#!/usr/bin/env python3
"""Write probe/names.txt: every public name whose A record is the home address. Stdlib only.

Run by a seat or person that can read SSM, whenever home-served names change. The home
address comes from SSM, is compared and never printed, and the output holds names only.
Names come from --route53 FILE (the authority, which seats cannot read) or --candidates
FILE (checked against public DNS), and both may be given. See docs/outside-probe.md.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

HOME_IP_PARAM = "/coilysiren/home/public-ip"
DOH = "https://cloudflare-dns.com/dns-query"
OUT = Path(__file__).resolve().parent / "names.txt"
# Dead names whose A record still points home, so the generator would re-add them. Drop an
# entry once its record is gone: tangled was deprovisioned 2026-08-13 (COI-6186).
EXCLUDE = {"tangled.coilysiren.me"}
HEADER = (
    "# Home-served public names, derived by probe/gen_names.py. Do not edit by hand.\n"
    "# Regenerate when a name is added to or leaves the home cluster, see docs/outside-probe.md.\n"
)

Resolver = Callable[[str], list[str]]


def home_ip() -> str:
    value = os.environ.get("HOME_PUBLIC_IP", "").strip()
    if not value:
        read = subprocess.run(
            ["aosguard", "ops", "aws", "ssm", "get-parameter", "--name", HOME_IP_PARAM,
             "--with-decryption", "--query", "Parameter.Value", "--output", "text"],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        value = read.stdout.strip()
    try:
        return str(ipaddress.IPv4Address(value))
    except ValueError:
        # The message of the real error would echo whatever was read.
        raise SystemExit("home address unreadable: set HOME_PUBLIC_IP or fix the SSM read") from None


def route53_names(path: Path, home: str) -> set[str]:
    """A records that hold the home address. Alias records have no address to match."""
    names = set()
    for record in json.loads(path.read_text())["ResourceRecordSets"]:
        values = [item["Value"] for item in record.get("ResourceRecords", [])]
        if record["Type"] == "A" and home in values:
            names.add(record["Name"].rstrip(".").lower())
    # A wildcard names no host that can be requested.
    return {name for name in names if "*" not in name and "\\052" not in name}


def doh(name: str) -> list[str]:
    query = urllib.parse.urlencode({"name": name, "type": "A"})
    request = urllib.request.Request(f"{DOH}?{query}", headers={"Accept": "application/dns-json"})
    with urllib.request.urlopen(request, timeout=15) as response:
        answers = json.load(response).get("Answer", [])
    return [answer["data"] for answer in answers if answer["type"] == 1]


def candidate_names(path: Path, home: str, resolve: Resolver = doh) -> tuple[set[str], set[str]]:
    """The candidates that resolve home, and the ones that do not."""
    wanted = {line.partition("#")[0].strip().lower() for line in path.read_text().splitlines()}
    wanted.discard("")
    kept = {name for name in wanted if home in resolve(name)}
    return kept, wanted - kept


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--route53", type=Path, action="append", default=[])
    parser.add_argument("--candidates", type=Path, action="append", default=[])
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)
    if not (args.route53 or args.candidates):
        parser.error("give --route53 or --candidates")
    home = home_ip()
    names: set[str] = set()
    for path in args.route53:
        names |= route53_names(path, home)
    for path in args.candidates:
        kept, dropped = candidate_names(path, home)
        names |= kept
        for name in sorted(dropped):
            print(f"not at home: {name}", file=sys.stderr)
    names -= EXCLUDE
    args.out.write_text(HEADER + "".join(f"{name}\n" for name in sorted(names)))
    print(f"wrote {len(names)} names to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
