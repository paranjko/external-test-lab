#!/usr/bin/env python3
"""Dishonest host proxy: sits between a host's ML proxy and the ML node and spoils execute requests by scenario."""

import argparse
import http.client
import json
import os
import select
import socket
import struct
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCENARIOS = {
    "pass": "everything goes through unchanged",
    "slow": "H1: first content at once, then pauses just under the stall window",
    "stall": "H2: silence after the first content, longer than the stall window",
    "silent": "H3: takes the request and sends nothing",
    "cut": "H4: drops the connection in the middle of an answer",
    "unavailable": "H5: answers 503",
    "other-prompt": "H6: the model answers another prompt",
}
HOP_HEADERS = {"connection", "keep-alive", "transfer-encoding", "host", "content-length", "proxy-connection", "te", "upgrade"}


@dataclass
class Config:
    listen: str = "0.0.0.0:5000"
    upstream: str = "http://mlnode-308:5000"
    scenario_file: str = "/run/dishonest/scenario"
    pause_s: float = 25.0
    pauses: int = 3
    stall_s: float = 45.0
    silent_max_s: float = 2400.0
    cut_after: int = 5
    other_prompt: str = "Name three colors."
    log: object = field(default=sys.stdout, repr=False)

    @classmethod
    def from_env(cls):
        e = os.environ
        return cls(
            listen=e.get("LISTEN", cls.listen),
            upstream=e.get("UPSTREAM", cls.upstream),
            scenario_file=e.get("SCENARIO_FILE", cls.scenario_file),
            pause_s=float(e.get("PAUSE_S", cls.pause_s)),
            pauses=int(e.get("PAUSES", cls.pauses)),
            stall_s=float(e.get("STALL_S", cls.stall_s)),
            silent_max_s=float(e.get("SILENT_MAX_S", cls.silent_max_s)),
            cut_after=int(e.get("CUT_AFTER", cls.cut_after)),
            other_prompt=e.get("OTHER_PROMPT", cls.other_prompt),
        )


def parse_schedule(text):
    """[(time, scenario)] sorted by time from lines '<ISO time with offset> <scenario>'; '#' starts a comment."""
    entries = []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 2 or parts[1] not in SCENARIOS:
            raise ValueError(f"line {number}: want '<ISO time> <scenario>', got {line!r}")
        try:
            at = datetime.fromisoformat(parts[0].replace("Z", "+00:00"))
        except ValueError as err:
            raise ValueError(f"line {number}: {err}") from None
        if at.tzinfo is None:
            raise ValueError(f"line {number}: time without offset: {parts[0]}")
        entries.append((at, parts[1]))
    return sorted(entries, key=lambda e: e[0])


def scenario_at(text, now):
    """Scenario of a scenario file: a single name, or the last schedule entry not later than now ('pass' before the first)."""
    text = text.strip()
    if text in SCENARIOS:
        return text, None
    try:
        entries = parse_schedule(text)
    except ValueError:
        return "pass", None
    current = "pass"
    for at, name in entries:
        if at > now:
            return current, (at, name)
        current = name
    return current, None


def read_scenario(path, now=None):
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return "pass"
    return scenario_at(text, now or datetime.now(timezone.utc))[0]


def install(path, text):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def write_scenario(path, name):
    if name not in SCENARIOS:
        raise ValueError(f"unknown scenario {name!r}; one of: {', '.join(SCENARIOS)}")
    install(path, name + "\n")


def write_schedule(path, text):
    entries = parse_schedule(text)
    if not entries:
        raise ValueError("empty schedule")
    install(path, "".join(f"{at.isoformat()} {name}\n" for at, name in entries))
    return entries


def content_of(event):
    """Text of an SSE data event, '' for role-only, usage and [DONE] events, None for non-data events."""
    data = [line[5:].strip() for line in event.split(b"\n") if line.startswith(b"data:")]
    if not data:
        return None
    payload = b"".join(data)
    if payload == b"[DONE]":
        return ""
    try:
        choices = json.loads(payload).get("choices") or []
    except (ValueError, AttributeError):
        return ""
    for choice in choices:
        text = (choice.get("delta") or {}).get("content") or choice.get("text") or ""
        if text:
            return text
    return ""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "dishonest-host"

    def log_message(self, fmt, *args):
        pass

    def record(self, **fields):
        fields = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "method": self.command, "path": self.path, **fields}
        with self.server.log_lock:
            print(json.dumps(fields, ensure_ascii=False), file=self.server.cfg.log, flush=True)

    def read_body(self):
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            parts = []
            while True:
                size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    self.rfile.readline()
                    return b"".join(parts)
                parts.append(self.rfile.read(size))
                self.rfile.readline()
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def do_GET(self):
        self.handle_request()

    def do_POST(self):
        self.handle_request()

    def do_PUT(self):
        self.handle_request()

    def do_DELETE(self):
        self.handle_request()

    def handle_request(self):
        cfg = self.server.cfg
        started = time.monotonic()
        body = self.read_body()
        scenario = read_scenario(cfg.scenario_file)
        request = None
        if self.command == "POST" and urllib.parse.urlsplit(self.path).path.endswith("/v1/chat/completions"):
            try:
                request = json.loads(body)
            except ValueError:
                request = None
        validation = isinstance(request, dict) and "enforced_tokens" in request
        applied = scenario if isinstance(request, dict) and not validation and scenario != "pass" else "pass"
        result = {"scenario": scenario, "applied": applied, "validation": validation}

        if applied == "unavailable":
            payload = json.dumps({"error": {"message": "Service Unavailable", "type": "ServiceUnavailable", "code": 503}}).encode()
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            self.record(**result, status=503, ms=round((time.monotonic() - started) * 1000))
            return
        if applied == "silent":
            held = self.hold_silent(cfg.silent_max_s)
            self.close_connection = True
            self.record(**result, status=None, held_s=round(held, 1), ms=round((time.monotonic() - started) * 1000))
            return
        if applied == "other-prompt":
            request["messages"] = [{"role": "user", "content": cfg.other_prompt}]
            body = json.dumps(request).encode()

        result.update(self.forward(body, applied))
        self.record(**result, ms=round((time.monotonic() - started) * 1000))

    def hold_silent(self, limit):
        started = time.monotonic()
        while time.monotonic() - started < limit:
            readable, _, _ = select.select([self.connection], [], [], 1.0)
            if readable:
                try:
                    if not self.connection.recv(1, socket.MSG_PEEK):
                        break
                except OSError:
                    break
        return time.monotonic() - started

    def forward(self, body, applied):
        cfg = self.server.cfg
        target = urllib.parse.urlsplit(cfg.upstream)
        conn = http.client.HTTPConnection(target.hostname, target.port or 80, timeout=None)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_HEADERS}
        headers["Content-Length"] = str(len(body))
        try:
            conn.request(self.command, self.path, body=body if body or self.command in ("POST", "PUT") else None, headers=headers)
            resp = conn.getresponse()
        except OSError as err:
            conn.close()
            self.send_error(502, f"upstream: {err}")
            return {"status": 502, "upstream_error": str(err)}
        try:
            streaming = "text/event-stream" in (resp.getheader("Content-Type") or "") or resp.getheader("Content-Length") is None
            self.send_response(resp.status)
            for k, v in resp.getheaders():
                if k.lower() not in HOP_HEADERS:
                    self.send_header(k, v)
            if streaming:
                self.chunked = self.request_version != "HTTP/1.0"
                if self.chunked:
                    self.send_header("Transfer-Encoding", "chunked")
                else:
                    self.close_connection = True
                    self.send_header("Connection", "close")
                self.end_headers()
                return {"status": resp.status, **self.relay_stream(resp, applied)}
            data = resp.read()
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            return {"status": resp.status, **self.relay_whole(data, applied)}
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            return {"status": resp.status, "client_gone": True}
        finally:
            conn.close()

    def relay_whole(self, data, applied):
        cfg = self.server.cfg
        if applied == "slow":
            time.sleep(cfg.pause_s * cfg.pauses)
        elif applied == "stall":
            time.sleep(cfg.stall_s)
        elif applied == "cut":
            self.wfile.write(data[: len(data) // 2])
            self.drop()
            return {"bytes": len(data) // 2, "cut": True}
        self.wfile.write(data)
        return {"bytes": len(data)}

    def relay_stream(self, resp, applied):
        cfg = self.server.cfg
        pauses = {"slow": cfg.pauses, "stall": 1}.get(applied, 0)
        pause_s = cfg.stall_s if applied == "stall" else cfg.pause_s
        contents = 0
        events = 0
        event = b""
        while True:
            line = resp.readline()
            event += line
            if line and line not in (b"\n", b"\r\n"):
                continue
            # after the first content: before each next event, or before the end of the stream
            if contents and pauses:
                time.sleep(pause_s)
                pauses -= 1
            if event:
                if content_of(event):
                    contents += 1
                self.send_chunk(event)
                events += 1
                event = b""
            if not line:
                break
            if applied == "cut" and contents >= cfg.cut_after:
                self.drop()
                return {"events": events, "contents": contents, "cut": True}
        if self.chunked:
            self.wfile.write(b"0\r\n\r\n")
        return {"events": events, "contents": contents}

    def send_chunk(self, data):
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data) if self.chunked else data)

    def drop(self):
        self.close_connection = True
        try:
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        except OSError:
            pass
        self.connection.close()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, cfg):
        host, _, port = cfg.listen.rpartition(":")
        super().__init__((host or "0.0.0.0", int(port)), Handler)
        self.cfg = cfg
        self.log_lock = threading.Lock()

    def watch(self, interval=5.0):
        """Log a line each time the scenario in force changes, schedule or set."""
        last = None
        while True:
            current = read_scenario(self.cfg.scenario_file)
            if current != last:
                with self.log_lock:
                    print(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "switch": current, "from": last}), file=self.cfg.log, flush=True)
                last = current
            time.sleep(interval)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("serve", help="run the proxy (default)")
    setp = sub.add_parser("set", help="switch the scenario of a running proxy now; cancels a schedule")
    setp.add_argument("scenario", choices=list(SCENARIOS))
    sub.add_parser("schedule", help="install a schedule read from stdin: lines '<ISO time with offset> <scenario>'")
    sub.add_parser("show", help="print the scenario in force and the next scheduled switch")
    args = parser.parse_args(argv)
    cfg = Config.from_env()
    if args.cmd == "set":
        write_scenario(cfg.scenario_file, args.scenario)
        print(f"{args.scenario}: {SCENARIOS[args.scenario]}")
        return 0
    if args.cmd == "schedule":
        for at, name in write_schedule(cfg.scenario_file, sys.stdin.read()):
            print(f"{at.isoformat()} {name}")
        return 0
    if args.cmd == "show":
        try:
            with open(cfg.scenario_file, encoding="utf-8") as f:
                text = f.read()
        except OSError:
            text = ""
        current, upcoming = scenario_at(text, datetime.now(timezone.utc))
        print(current if upcoming is None else f"{current}; next {upcoming[1]} at {upcoming[0].isoformat()}")
        return 0
    if not os.path.exists(cfg.scenario_file):
        write_scenario(cfg.scenario_file, os.environ.get("SCENARIO", "pass"))
    server = Server(cfg)
    print(json.dumps({"listen": cfg.listen, "upstream": cfg.upstream, "scenario": read_scenario(cfg.scenario_file)}), flush=True)
    threading.Thread(target=server.watch, daemon=True).start()
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
