#!/usr/bin/env python3
"""Forced command of the epoch-watch SSH key on a gateway host: reads its gateway, writes nothing.

authorized_keys: command="epoch-watch-gate <container> <accounting.db>"
"""
import json
import os
import re
import sqlite3
import subprocess
import sys
import urllib.request

STATS = "http://127.0.0.1:19146/api/v1/epochs"
METRICS = "http://127.0.0.1:18146/metrics"


def get(url):
    with urllib.request.urlopen(url, timeout=30) as resp:
        return resp.read()


def docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=30, check=True).stdout.strip()


def health(container):
    """The health line of gateway-accounting/snapshots.sh, without its time and host."""
    state = docker("inspect", "-f", "{{.RestartCount}} {{.State.StartedAt}} {{.State.Status}}", container)
    image = docker("inspect", "-f", "{{.Config.Image}} {{.Image}}", container)
    memory = docker("stats", "--no-stream", "--format", "{{.MemUsage}}", container)
    lines = get(METRICS).decode().splitlines()
    rss = [x.split()[-1] for x in lines if x.startswith("process_resident_memory_bytes")]
    refused = [re.sub('["}]', "", x.split("{", 1)[1]) for x in lines
               if x.startswith("devshard_gateway_limit_rejections_total{")]
    return (f"restarts/started/status={state} | mem {memory} | rss "
            + (f"{float(rss[0]) / 2 ** 20:.0f}MiB" if rss else "?")
            + f" | rejections {'; '.join(refused) or 'none'} | image {image}\n")


def ledger(db):
    # One read transaction, so every table comes from the same database state.
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.execute("BEGIN")
    for line in conn.iterdump():
        yield line + "\n"


def main(argv, command):
    container, db = argv
    m = re.fullmatch(r"(health|ledger)|(events|participants) (\d{1,9})", command)
    if not m:
        print("epoch-watch-gate: refused", file=sys.stderr)
        return 1
    if m[1] == "health":
        sys.stdout.write(health(container))
    elif m[1] == "ledger":
        sys.stdout.writelines(ledger(db))
    else:
        body = get(f"{STATS}/{m[3]}/{m[2]}")
        json.loads(body)
        sys.stdout.write(body.decode())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ.get("SSH_ORIGINAL_COMMAND", "")))
