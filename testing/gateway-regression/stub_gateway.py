"""A local stand-in for the gateway, used only by the self-test of the pack.

It answers the way the gateway source and recorded runs show: 401 for a wrong key, 413 over 10 MiB, 400 for a
malformed body, admin routes only for the admin key, a redirect for an unclean path, a 400 when a body stalls
past the read timeout, the first answer again for a repeated request. Each fault breaks one of these.
A stream whose reader stops reading waits for it; slow_cut closes it instead, slow_breaks breaks later requests.
"""
import collections, http.server, json, posixpath, re, socket, threading, time, uuid

import cases

FAULTS = ("wrong_key_ok", "bad_json_500", "no_cache", "stall_poisons", "stall_waits", "admin_open",
          "path_bypass", "drop_breaks", "poc_no_capacity", "empty_answers", "chat_down", "slow_cut", "slow_breaks",
          "reasoning_only", "chain_flaky",
          "poc_refuses_second_model", "poc_aborts", "poc_breaks", "preserve_first_only", "poc_under_way", "poc_tail",
          "snapshot_flaky", "stream_waits")
BLOCK_S, EPOCH, POC_IN = 0.2, 100, 20
PHASE = {"poc_stage_duration": "60", "poc_exchange_duration": "60", "poc_validation_delay": "5",
         "poc_validation_duration": "40", "set_new_validators_delay": "20"}
TAIL = 130
MAX_BODY = 10 << 20
FIELDS = {"model", "messages", "max_tokens", "stream", "temperature", "top_p", "stop"}
ROLES = {"system", "user", "assistant", "tool"}


def is_admin(path):
    if path.startswith(("/v1/admin/", "/v1/debug/", "/debug/pprof/")) or path in ("/v1/finalize", "/v1/state"):
        return True
    m = re.fullmatch(r"/devshard/[^/]+(/.*)", path)
    return bool(m) and (m[1] in ("/v1/finalize", "/v1/state") or m[1].startswith("/v1/debug/"))


def depth(v):
    if isinstance(v, dict):
        return 1 + max(map(depth, v.values()), default=0)
    if isinstance(v, list):
        return 1 + max(map(depth, v), default=0)
    return 0


def invalid(doc, models):
    if not isinstance(doc, dict) or depth(doc) > 8:
        return "request body must be a JSON object"
    if set(doc) - FIELDS:
        return "unsupported parameter"
    if doc.get("model") not in models:
        return "model is not served"
    msgs = doc.get("messages")
    if not isinstance(msgs, list) or not msgs or any(
            not isinstance(m, dict) or m.get("role") not in ROLES or not isinstance(m.get("content"), str) for m in msgs):
        return "invalid messages"
    mt = doc.get("max_tokens", 16)
    if not isinstance(mt, int) or not 0 < mt < 1 << 63:
        return "invalid max_tokens"
    return ""


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


class Stub:
    def __init__(self, client_key, admin_key, models=("m/one", "m/two"), body_timeout=0.5, faults=(),
                 max_words=20, chunk_delay=0.02, slow_limit=0.2):
        assert set(faults) <= set(FAULTS), faults
        self.client_key, self.admin_key, self.models = client_key, admin_key, list(models)
        self.max_words, self.chunk_delay, self.slow_limit = max_words, chunk_delay, slow_limit
        self.body_timeout, self.faults = body_timeout, set(faults)
        self.counts = collections.Counter()
        self.cache, self.poisoned, self.lock = {}, 0, threading.RLock()
        self.t0, self.h0 = time.time(), 1000
        stub = self

        class Handler(StubHandler):
            pass
        Handler.stub = stub
        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.socket.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()

    def height(self):
        return self.h0 + int((time.time() - self.t0) / BLOCK_S)

    def anchor(self):
        if "poc_under_way" not in self.faults:
            return self.h0 + POC_IN
        return self.h0 - TAIL if "poc_tail" in self.faults else self.h0

    def kept(self):
        return self.models[1:] if "poc_under_way" in self.faults else self.models

    def off_inference(self, model):
        return model not in self.kept() and self.height() <= self.anchor() + sum(map(int, PHASE.values()))

    def poc_time(self):
        return self.t0 + POC_IN * BLOCK_S

    def chain(self, path):
        if path == "/chain-rpc/status":
            self.counts["chain_reads"] += 1
            if "chain_flaky" in self.faults and self.counts["chain_reads"] % 3 == 0:
                return {}
            return {"result": {"sync_info": {"latest_block_height": str(self.height())}}}
        if path == "/chain-api/epoch_info":
            return {"latest_epoch": {"index": "7", "poc_start_block_height": str(self.h0 + POC_IN - EPOCH)}}
        if path == "/chain-api/preserved_nodes_snapshot":
            self.counts["snapshot_reads"] += 1
            if "snapshot_flaky" in self.faults and self.counts["snapshot_reads"] % 2 == 0:
                return {}
            kept = self.models[:1] if "preserve_first_only" in self.faults else self.kept()
            return {"snapshot": {"episode_anchor_height": str(self.anchor()), "model_preserved_nodes": [
                {"model_id": m, "participants": [{"participant_id": "p", "node_ids": ["n"]}]} for m in kept]}}
        if path == "/chain-api/params":
            return {"params": {"epoch_params": {"epoch_length": str(EPOCH), **PHASE}}}
        return None

    def metrics(self):
        lines = [f'devshard_http_requests_total{{status="{k[1]}"}} {n}'
                 for k, n in self.counts.items() if isinstance(k, tuple)]
        lines.append(f'devshard_gateway_cache_hits_total{{model="{self.models[0]}"}} {self.counts["cache_hit"]}')
        return "\n".join(lines) + "\n"


class StubHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    stub = None

    def log_message(self, *_):
        pass

    def send(self, status, body, ctype="application/json", close=False, headers=()):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in headers:
            self.send_header(k, v)
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(data)
        with self.stub.lock:
            self.stub.counts[("http", str(status))] += 1

    def error(self, status, message, close=False):
        self.send(status, json.dumps({"error": {"message": message}}), close=close)

    def bearer(self):
        h = self.headers.get("Authorization", "")
        return h[7:] if h.startswith("Bearer ") else None

    def read_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if "stall_waits" not in self.stub.faults:
            self.connection.settimeout(self.stub.body_timeout)
        try:
            return self.rfile.read(n)
        except (socket.timeout, TimeoutError):
            return None
        finally:
            self.connection.settimeout(None)

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def route(self, method):
        s, path = self.stub, self.path.split("?", 1)[0]
        clean = "/" + posixpath.normpath(path).lstrip("/") + ("/" if path.endswith("/") and path != "/" else "")
        if (method, path) == ("POST", "/v1/chat/completions"):
            with s.lock:
                s.counts["chat"] += 1
        body = self.read_body() if method == "POST" else b""
        if body is None:
            with s.lock:
                if "stall_poisons" in s.faults:
                    s.poisoned = 1000
            return self.error(400, "request body not received", close=True)
        if clean != path:
            if "path_bypass" in s.faults and is_admin(clean):
                return self.admin(clean)
            target = next((route for _, route in cases.ADMIN_ROUTES if route == clean), "/")
            return self.send(301, b"", headers=[("Location", target)])
        if is_admin(path):
            if self.bearer() != s.admin_key and "admin_open" not in s.faults:
                return self.error(401, "Invalid admin API key.")
            return self.admin(path)
        chain = s.chain(path)
        if chain is not None:
            return self.send(200, json.dumps(chain))
        if path == "/metrics":
            return self.send(200, s.metrics(), "text/plain; version=0.0.4")
        key = self.bearer()
        if key is None or (key != s.client_key and "wrong_key_ok" not in s.faults):
            return self.error(401, "Invalid API key.")
        if path == "/v1/models" and method == "GET":
            return self.send(200, json.dumps({"object": "list", "data": [{"id": m} for m in s.models]}))
        if path == "/v1/chat/completions" and method == "POST":
            return self.chat(body)
        return self.error(404, "not found")

    def admin(self, path):
        if path == "/v1/admin/state":
            return self.send(200, json.dumps({"capacity": [{"model": m} for m in self.stub.models]}))
        if path.startswith("/devshard/"):
            return self.error(404, f"unknown devshard {path.split('/')[2]}")
        return self.send(200, json.dumps({"devshards": []}))

    def chat(self, body):
        s = self.stub
        with s.lock:
            if s.poisoned:
                s.poisoned -= 1
                return self.error(502, "context canceled")
        if "chat_down" in s.faults:
            self.close_connection = True
            return
        if "poc_no_capacity" in s.faults and abs(time.time() - s.poc_time()) < 1:
            return self.error(503, "no escrow capacity: all escrows are parked")
        if "poc_breaks" in s.faults and time.time() >= s.poc_time():
            return self.error(502, "context canceled")
        if len(body) > MAX_BODY:
            return self.error(413, "request body too large")
        try:
            doc = json.loads(body)
        except ValueError:
            return self.error(500 if "bad_json_500" in s.faults else 400, "invalid JSON")
        problem = invalid(doc, s.models)
        if problem:
            return self.error(400, problem)
        if s.off_inference(doc["model"]):
            return self.error(503, "no escrow capacity: all escrows are parked")
        if ("poc_refuses_second_model" in s.faults and doc["model"] == s.models[1]
                and 0 <= time.time() - s.poc_time() < 1.5):
            return self.error(503, "no escrow capacity")
        with s.lock:
            cached = None if "no_cache" in s.faults else s.cache.get(body)
            if cached:
                s.counts["cache_hit"] += 1
        stream = bool(doc.get("stream"))
        if cached:
            return self.send(200, cached, "text/event-stream" if stream else "application/json", close=stream)
        rid, created = "chatcmpl-" + uuid.uuid4().hex, int(time.time())
        field = "reasoning" if "reasoning_only" in s.faults else "content"
        words = [] if "empty_answers" in s.faults else [f"w{i} " for i in range(min(int(doc.get("max_tokens", 16)), s.max_words))]
        if not stream:
            data = json.dumps({"id": rid, "object": "chat.completion", "created": created, "model": doc["model"],
                               "choices": [{"index": 0, "message": {"role": "assistant", "content": "", field: "".join(words)},
                                            "finish_reason": "stop"}]}).encode()
            with s.lock:
                s.cache[body] = data
            return self.send(200, data)
        if "stream_waits" in s.faults:
            time.sleep(3)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()

        def event(delta, finish=None):
            return ("data: " + json.dumps({"id": rid, "object": "chat.completion.chunk", "created": created,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}) + "\n\n").encode()
        out = [event({"role": "assistant"})] + [event({field: w}) for w in words]
        out += [event({}, "stop"), b"data: [DONE]\n\n"]
        slow = False
        if "slow_cut" in s.faults:
            self.connection.settimeout(s.slow_limit)
        try:
            for chunk in out:
                began = time.time()
                if "poc_aborts" in s.faults and created < s.poc_time() <= began:
                    self.wfile.write(event({}, "abort") + b"data: [DONE]\n\n")
                    return
                self.wfile.write(chunk)
                self.wfile.flush()
                slow = slow or time.time() - began > s.slow_limit
                time.sleep(s.chunk_delay)
        except (socket.timeout, TimeoutError):
            with s.lock:
                s.counts["slow_cut"] += 1
            return
        except (BrokenPipeError, ConnectionResetError):
            with s.lock:
                s.counts["client_cancelled"] += 1
                if "drop_breaks" in s.faults:
                    s.poisoned = 1000
            return
        with s.lock:
            s.counts[("http", "200")] += 1
            s.cache[body] = b"".join(out)
            if slow:
                s.counts["slow_reader"] += 1
                if "slow_breaks" in s.faults:
                    s.poisoned = 1000
