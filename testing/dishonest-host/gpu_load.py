#!/usr/bin/env python3
"""Slow decode (H7): load the memory bandwidth of the GPU next to the model until the first PoC after the start ends."""

import json
import os
import signal
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Config:
    buffer_mb: int = 128
    state_url: str = "http://mlnode-308:8080/api/v1/state"
    start_at: float = 0.0
    stop_at: float = 0.0
    poll_s: float = 2.0
    log_s: float = 60.0
    log: object = field(default=sys.stdout, repr=False)

    @classmethod
    def from_env(cls):
        e = os.environ
        return cls(
            buffer_mb=int(e.get("BUFFER_MB", cls.buffer_mb)),
            state_url=e.get("STATE_URL", cls.state_url),
            start_at=parse_time(e.get("START_AT", "")),
            stop_at=parse_time(e.get("STOP_AT", "")),
            poll_s=float(e.get("POLL_S", cls.poll_s)),
            log_s=float(e.get("LOG_S", cls.log_s)),
        )


def parse_time(text):
    if not text:
        return 0.0
    at = datetime.fromisoformat(text)
    if at.tzinfo is None:
        raise ValueError(f"time without offset: {text}")
    return at.timestamp()


def in_poc(state):
    return state.get("state") != "INFERENCE" or state.get("poc_status", "IDLE") != "IDLE"


def read_state(url):
    with urllib.request.urlopen(url, timeout=5) as resp:
        return json.load(resp)


class TorchLoad:
    """Copies a buffer back and forth on the GPU: each copy reads and writes its whole size."""

    def __init__(self, buffer_mb):
        import torch

        self.torch = torch
        half = buffer_mb * 1024 * 1024 // 2
        self.a = torch.empty(half, dtype=torch.uint8, device="cuda")
        self.b = torch.empty_like(self.a)
        self.bytes_per_copy = 2 * half

    def run(self, seconds):
        moved, until = 0, time.monotonic() + seconds
        while time.monotonic() < until:
            for _ in range(20):
                self.b.copy_(self.a)
                self.a.copy_(self.b)
            self.torch.cuda.synchronize()
            moved += 40 * self.bytes_per_copy
        return moved


class Runner:
    def __init__(self, cfg, load_factory, state=read_state, clock=time.time, sleep=time.sleep):
        self.cfg, self.load_factory, self.state, self.clock, self.sleep = cfg, load_factory, state, clock, sleep
        self.stopping = False

    def log(self, **record):
        record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock())), **record}
        print(json.dumps(record), file=self.cfg.log, flush=True)

    def run(self):
        cfg = self.cfg
        while cfg.start_at and self.clock() < cfg.start_at and not self.stopping:
            self.sleep(min(cfg.poll_s, cfg.start_at - self.clock()))
        if self.stopping:
            return self.finish("signal")
        load = self.load_factory(cfg.buffer_mb)
        self.log(event="start", buffer_mb=cfg.buffer_mb)
        seen_idle, seen_poc, last, moved, since = False, False, None, 0, self.clock()
        while True:
            if self.stopping:
                return self.finish("signal")
            if cfg.stop_at and self.clock() >= cfg.stop_at:
                return self.finish("stop_at")
            try:
                state = self.state(cfg.state_url)
                poc = in_poc(state)
                key = (state.get("state"), state.get("poc_status"))
                if key != last:
                    self.log(event="state", state=key[0], poc_status=key[1])
                    last = key
                if not poc:
                    if seen_poc:
                        return self.finish("poc_ended")
                    seen_idle = True
                elif seen_idle:
                    seen_poc = True
            except Exception as exc:  # the ML node may restart; keep the load and the deadline
                if last != "error":
                    self.log(event="state_error", error=str(exc)[:200])
                    last = "error"
            moved += load.run(cfg.poll_s)
            if self.clock() - since >= cfg.log_s:
                self.log(event="rate", gb_per_s=round(moved / (self.clock() - since) / 1e9, 1))
                moved, since = 0, self.clock()

    def finish(self, reason):
        self.log(event="stop", reason=reason)
        return reason


def main():
    cfg = Config.from_env()
    if not cfg.stop_at:
        sys.exit("STOP_AT is required: the load must end before the next PoC")
    runner = Runner(cfg, TorchLoad)

    def stop(*_):
        runner.stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    runner.run()


if __name__ == "__main__":
    main()
