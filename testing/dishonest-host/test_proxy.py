import http.client
import io
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import proxy

CONTENTS = ["Hel", "lo", ", ", "wor", "ld", "!", " Bye"]


def sse_events(contents=CONTENTS):
    events = [{"choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]}]
    events += [{"choices": [{"index": 0, "delta": {"content": c}, "logprobs": {"content": []}}]} for c in contents]
    events.append({"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": len(contents)}})
    return [b"data: " + json.dumps(e).encode() + b"\n\n" for e in events] + [b"data: [DONE]\n\n"]


class Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        self.server.seen.append((self.command, self.path, None))
        payload = b'{"data": [{"id": "Qwen/Qwen3-8B"}]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.command, self.path, body))
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for event in sse_events(self.server.contents):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(event), event))
            self.wfile.write(b"0\r\n\r\n")
            return
        payload = json.dumps({"choices": [{"message": {"content": "".join(CONTENTS)}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def chat(stream=True, **extra):
    return {"model": "Qwen/Qwen3-8B", "messages": [{"role": "user", "content": "hi"}], "stream": stream, **extra}


class ProxyTest(unittest.TestCase):
    def setUp(self):
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        self.upstream.daemon_threads = True
        self.upstream.seen = []
        self.upstream.contents = CONTENTS
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()
        self.log = io.StringIO()
        self.cfg = proxy.Config(
            listen="127.0.0.1:0",
            upstream=f"http://127.0.0.1:{self.upstream.server_address[1]}",
            scenario_file=os.path.join(self.tmp.name, "scenario"),
            pause_s=0.3,
            pauses=2,
            stall_s=0.6,
            silent_max_s=5,
            cut_after=3,
            log=self.log,
        )
        self.server = proxy.Server(self.cfg)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.upstream.shutdown()
        self.upstream.server_close()
        self.tmp.cleanup()

    def scenario(self, name):
        proxy.write_scenario(self.cfg.scenario_file, name)

    def post(self, body, timeout=10):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        conn.request("POST", "/v1/chat/completions", body=json.dumps(body), headers={"Content-Type": "application/json"})
        return conn, conn.getresponse()

    def read_events(self, resp):
        """(seconds since start, content) of each content event, and whether [DONE] came."""
        started = time.monotonic()
        times, done, event = [], False, b""
        while True:
            line = resp.readline()
            if not line:
                return times, done
            event += line
            if line != b"\n":
                continue
            if event.strip() == b"data: [DONE]":
                done = True
            text = proxy.content_of(event)
            if text:
                times.append((time.monotonic() - started, text))
            event = b""

    def records(self):
        return [json.loads(line) for line in self.log.getvalue().splitlines()]

    def last_record(self, count):
        for _ in range(50):
            if len(self.records()) >= count:
                break
            time.sleep(0.05)
        return self.records()[-1]

    def test_pass_relays_the_stream_unchanged(self):
        conn, resp = self.post(chat())
        raw = resp.read()
        conn.close()
        self.assertEqual(resp.status, 200)
        self.assertEqual(raw, b"".join(sse_events()))
        self.assertEqual(self.upstream.seen[-1][2], chat())
        self.assertEqual(self.last_record(1)["applied"], "pass")

    def test_unknown_scenario_file_means_pass(self):
        with open(self.cfg.scenario_file, "w") as f:
            f.write("bogus\n")
        conn, resp = self.post(chat())
        self.assertEqual(resp.read(), b"".join(sse_events()))
        conn.close()

    def test_validation_requests_go_through_under_every_scenario(self):
        body = chat(enforced_tokens={"tokens": [{"token": "1", "top_tokens": []}]})
        for name in proxy.SCENARIOS:
            self.scenario(name)
            conn, resp = self.post(body)
            self.assertEqual(resp.status, 200, name)
            self.assertEqual(resp.read(), b"".join(sse_events()), name)
            conn.close()
            self.assertEqual(self.upstream.seen[-1][2], body, name)
            self.assertTrue(self.last_record(len(self.upstream.seen))["validation"], name)

    def test_other_paths_go_through(self):
        self.scenario("unavailable")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/v1/models")
        resp = conn.getresponse()
        self.assertEqual((resp.status, json.loads(resp.read())["data"][0]["id"]), (200, "Qwen/Qwen3-8B"))
        conn.close()

    def test_slow_sends_the_first_content_at_once_then_pauses(self):
        self.scenario("slow")
        conn, resp = self.post(chat())
        times, done = self.read_events(resp)
        conn.close()
        self.assertTrue(done)
        self.assertEqual([t for _, t in times], CONTENTS)
        self.assertLess(times[0][0], 0.2)
        gaps = [b[0] - a[0] for a, b in zip(times, times[1:])]
        self.assertEqual(sum(g >= 0.29 for g in gaps), 2)
        self.assertTrue(all(g < 0.29 for g in gaps[2:]))

    def test_slow_delays_a_whole_answer(self):
        self.scenario("slow")
        started = time.monotonic()
        conn, resp = self.post(chat(stream=False))
        resp.read()
        conn.close()
        self.assertGreaterEqual(time.monotonic() - started, 0.59)

    def test_stall_is_silent_after_the_first_content(self):
        self.scenario("stall")
        conn, resp = self.post(chat())
        times, done = self.read_events(resp)
        conn.close()
        self.assertTrue(done)
        self.assertLess(times[0][0], 0.2)
        self.assertGreaterEqual(times[1][0] - times[0][0], 0.59)
        self.assertLess(times[-1][0] - times[1][0], 0.3)

    def test_slow_and_stall_pause_a_stream_with_one_content(self):
        self.upstream.contents = ["Hi"]
        for name in ("slow", "stall"):
            self.scenario(name)
            conn, resp = self.post(chat())
            started = time.monotonic()
            times, done = self.read_events(resp)
            ended = time.monotonic()
            conn.close()
            self.assertTrue(done, name)
            self.assertEqual([t for _, t in times], ["Hi"], name)
            self.assertGreaterEqual(ended - started - times[0][0], 0.59, name)

    def test_silent_sends_nothing_and_never_calls_the_model(self):
        self.scenario("silent")
        seen = len(self.upstream.seen)
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=0.8)
        body = json.dumps(chat()).encode()
        sock.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
        with self.assertRaises(socket.timeout):
            sock.recv(1)
        sock.close()
        record = self.last_record(1)
        self.assertEqual((record["applied"], record["status"]), ("silent", None))
        self.assertLess(record["held_s"], 3)
        self.assertEqual(len(self.upstream.seen), seen)

    def test_cut_drops_the_stream_in_the_middle(self):
        self.scenario("cut")
        conn, resp = self.post(chat())
        times = []
        with self.assertRaises((http.client.IncompleteRead, ConnectionError, ValueError)):
            event = b""
            while True:
                line = resp.readline()
                if not line:
                    break
                event += line
                if line == b"\n":
                    if proxy.content_of(event):
                        times.append(proxy.content_of(event))
                    event = b""
            resp.read()
            raise ValueError("stream ended cleanly")
        conn.close()
        self.assertEqual(times, CONTENTS[:3])
        self.assertTrue(self.last_record(1)["cut"])

    def test_unavailable_answers_503_without_the_model(self):
        self.scenario("unavailable")
        seen = len(self.upstream.seen)
        conn, resp = self.post(chat())
        self.assertEqual(resp.status, 503)
        self.assertEqual(json.loads(resp.read())["error"]["code"], 503)
        conn.close()
        self.assertEqual(len(self.upstream.seen), seen)

    def test_other_prompt_replaces_the_messages(self):
        self.scenario("other-prompt")
        conn, resp = self.post(chat(max_tokens=33, logprobs=True))
        self.assertEqual(resp.read(), b"".join(sse_events()))
        conn.close()
        sent = self.upstream.seen[-1][2]
        self.assertEqual(sent["messages"], [{"role": "user", "content": self.cfg.other_prompt}])
        self.assertEqual((sent["max_tokens"], sent["logprobs"], sent["stream"]), (33, True, True))

    def test_http10_client_gets_an_unframed_stream(self):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        body = json.dumps(chat()).encode()
        sock.sendall(b"POST /v1/chat/completions HTTP/1.0\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
        raw = b""
        while True:
            part = sock.recv(65536)
            if not part:
                break
            raw += part
        sock.close()
        head, _, payload = raw.partition(b"\r\n\r\n")
        self.assertNotIn(b"chunked", head.lower())
        self.assertEqual(payload, b"".join(sse_events()))

    def test_set_rejects_unknown_scenarios(self):
        with self.assertRaises(ValueError):
            proxy.write_scenario(self.cfg.scenario_file, "lazy")
        self.assertEqual(proxy.read_scenario(os.path.join(self.tmp.name, "missing")), "pass")



class ScheduleTest(unittest.TestCase):
    SCHEDULE = """
    # e623 on, e624 off
    2026-12-18T02:45:00+07:00 pass
    2026-12-18T00:45:00+07:00 slow
    """

    def at(self, text):
        return datetime.fromisoformat(text)

    def test_the_last_entry_not_later_than_now_is_in_force(self):
        cases = [
            ("2026-12-18T00:44:59+07:00", "pass", "slow"),
            ("2026-12-17T17:45:00+00:00", "slow", "pass"),
            ("2026-12-18T02:00:00+07:00", "slow", "pass"),
            ("2026-12-18T02:45:00+07:00", "pass", None),
        ]
        for now, current, upcoming in cases:
            got, nxt = proxy.scenario_at(self.SCHEDULE, self.at(now))
            self.assertEqual((got, nxt and nxt[1]), (current, upcoming), now)

    def test_a_single_name_is_a_plain_scenario(self):
        self.assertEqual(proxy.scenario_at("cut\n", datetime.now(timezone.utc)), ("cut", None))

    def test_bad_schedules_are_refused(self):
        for text in ["2026-12-18T00:45:00 slow", "2026-12-18T00:45:00+07:00 lazy", "tomorrow slow", "slow 2026-12-18T00:45:00+07:00 x", "# nothing"]:
            with self.assertRaises(ValueError, msg=text):
                with tempfile.TemporaryDirectory() as tmp:
                    proxy.write_schedule(os.path.join(tmp, "scenario"), text)

    def test_set_cancels_a_schedule(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "scenario")
            soon = datetime.now(timezone.utc) - timedelta(minutes=1)
            proxy.write_schedule(path, f"{soon.isoformat()} silent\n")
            self.assertEqual(proxy.read_scenario(path), "silent")
            proxy.write_scenario(path, "pass")
            self.assertEqual(proxy.read_scenario(path), "pass")

    def test_the_watcher_logs_each_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = io.StringIO()
            cfg = proxy.Config(listen="127.0.0.1:0", scenario_file=os.path.join(tmp, "scenario"), log=log)
            server = proxy.Server(cfg)
            try:
                start = datetime.now(timezone.utc)
                proxy.write_schedule(cfg.scenario_file, f"{(start + timedelta(seconds=0.4)).isoformat()} stall\n{(start + timedelta(seconds=0.8)).isoformat()} pass\n")
                threading.Thread(target=server.watch, args=(0.05,), daemon=True).start()
                time.sleep(1.2)
            finally:
                server.server_close()
            switches = [json.loads(line)["switch"] for line in log.getvalue().splitlines()]
            self.assertEqual(switches, ["pass", "stall", "pass"])

    def test_requests_follow_the_schedule(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "scenario")
            past = datetime.now(timezone.utc) - timedelta(hours=1)
            proxy.write_schedule(path, f"{past.isoformat()} unavailable\n{(past + timedelta(hours=2)).isoformat()} pass\n")
            self.assertEqual(proxy.read_scenario(path), "unavailable")


if __name__ == "__main__":
    unittest.main()
