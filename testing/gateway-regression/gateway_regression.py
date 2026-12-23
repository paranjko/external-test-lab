#!/usr/bin/env python3
"""Smoke and regression pack for a deployed gateway, sent as a client over HTTP(S).

Settings come only from the environment, so no key reaches the command line, the output or the report:
  GATEWAY_URL         base URL the clients use, e.g. https://host/gateway/v6
  GATEWAY_CLIENT_KEY  a client key of that gateway
  GATEWAY_ADMIN_KEY   optional; the checks that need it are SKIP without it
  GATEWAY_ADMIN_URL   optional; where admin routes and /metrics answer, default GATEWAY_URL
  GATEWAY_METRICS_KEY optional; the bearer for /metrics, default GATEWAY_ADMIN_KEY
  GATEWAY_MODELS      optional, comma-separated; default: the models listed by /v1/models
  GATEWAY_BASELINE_URL, GATEWAY_BASELINE_CLIENT_KEY   the baseline build for hard-prompts
  GATEWAY_CHAIN_RPC, GATEWAY_CHAIN_API                the chain for poc-start and the PoC phase
Usage: gateway_regression.py [--group NAME ...] [--report FILE] [--markdown FILE] [--requests FILE] [options]
slow-reader runs only when named; so do poc-start and poc-drop, which wait for the next PoC start.
Exit 0 when no check is FAIL, 1 otherwise.
Without GATEWAY_URL or GATEWAY_CLIENT_KEY every check is SKIP.
"""
import argparse, collections, concurrent.futures, contextlib, http.client, json, os, socket, ssl, sys, threading, time
import urllib.parse, uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases  # noqa: E402

PHASE = ("poc_stage_duration", "poc_exchange_duration", "poc_validation_delay", "poc_validation_duration",
         "set_new_validators_delay")
GROUPS = ("smoke", "keys", "bad-client", "admin", "body-stall", "cache", "stream-drop", "hard-prompts",
          "slow-reader", "poc-start", "poc-drop")
AT_POC = ("poc-start", "poc-drop")
DEFAULT_GROUPS = GROUPS[:-3]
CHAT = "/v1/chat/completions"
Answer = collections.namedtuple("Answer", "status headers body seconds error")


class ChainError(Exception):
    pass


class Report:
    def __init__(self, secrets):
        self.secrets = [s for s in secrets if s]
        self.rows, self.requests = [], []

    def clean(self, text):
        for s in self.secrets:
            text = text.replace(s, "***")
        return text

    def add(self, group, check, verdict, detail=""):
        group, check = self.clean(str(group)), self.clean(str(check))
        detail = self.clean(" ".join(str(detail).split()))[:300]
        self.rows.append({"group": group, "check": check, "verdict": verdict, "detail": detail})
        print(f"{verdict:4} {group} / {check}: {detail}", flush=True)

    def counts(self):
        return collections.Counter(r["verdict"] for r in self.rows)


def tls():
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def small_buffer(addr, timeout, rcvbuf):
    """socket.create_connection with a receive buffer, which has to be set before the connect."""
    error = OSError(f"no address for {addr[0]}")
    for family, kind, proto, _, to in socket.getaddrinfo(*addr, type=socket.SOCK_STREAM):
        sock = socket.socket(family, kind, proto)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
            sock.settimeout(timeout)
            sock.connect(to)
            return sock
        except OSError as e:
            sock.close()
            error = e
    raise error


def connect(url, timeout, rcvbuf=0):
    addr = (url.hostname, url.port or (443 if url.scheme == "https" else 80))
    sock = small_buffer(addr, timeout, rcvbuf) if rcvbuf else socket.create_connection(addr, timeout)
    if url.scheme == "https":
        sock = tls().wrap_socket(sock, server_hostname=url.hostname)
    return sock


def open_conn(url, timeout):
    if url.scheme == "https":
        return http.client.HTTPSConnection(url.hostname, url.port, timeout=timeout,
                                           context=tls())
    return http.client.HTTPConnection(url.hostname, url.port, timeout=timeout)


def call_path(url, method, path, key=None, body=None, timeout=120, rid=None):
    """One request on a new connection with the path sent as given, not normalised."""
    headers = {"X-Request-Id": rid or "gwreg-" + uuid.uuid4().hex[:12]}
    if key is not None:
        headers["Authorization"] = "Bearer " + key
    if body is not None:
        headers["Content-Type"] = "application/json"
    conn, t0 = open_conn(url, timeout), time.time()
    try:
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        return Answer(resp.status, {k.lower(): v for k, v in resp.getheaders()}, data, time.time() - t0, "")
    except (OSError, http.client.HTTPException) as e:
        return Answer(0, {}, b"", time.time() - t0, f"{type(e).__name__}: {e}")
    finally:
        conn.close()


def call(url, method, route, key=None, body=None, **kw):
    if isinstance(body, str):
        body = body.encode()
    return call_path(url, method, url.path.rstrip("/") + route, key, body, **kw)


def brief(a):
    if a.status == 0:
        return f"no answer ({a.error})"
    return f"{a.status} {a.body[:120].decode('utf-8', 'replace')}"


def chat_body(model, text, stream=False, max_tokens=16):
    return json.dumps({"model": model, "stream": stream, "max_tokens": max_tokens,
                       "messages": [{"role": "user", "content": text}]})


def sse(body):
    """Client view of an SSE answer: event ids, content, finish reason, whether [DONE] came."""
    ids, text, finish, done = [], "", "", False
    for line in body.decode("utf-8", "replace").splitlines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            done = True
            continue
        try:
            ev = json.loads(data)
        except ValueError:
            continue
        if ev.get("id") and ev["id"] not in ids:
            ids.append(ev["id"])
        for ch in ev.get("choices") or []:
            delta = ch.get("delta") or {}
            text += "".join(delta.get(k) or "" for k in ("content", "reasoning", "reasoning_content"))
            finish = ch.get("finish_reason") or finish
    return {"id": ids[0] if ids else None, "ids": ids, "text": text, "finish": finish, "done": done}


def until_content(resp):
    """Lines of a stream up to its first content; False when it ended before any."""
    got = b""
    for _ in range(2000):
        line = resp.readline()
        got += line
        if not line or (line.startswith(b"data:") and sse(line)["text"]):
            return got, bool(line)
    return got, False


def shut(sock):
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


def ended(status):
    return "answered" if status == 200 else "refused" if status else "no answer"


def stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + f".{int(t % 1 * 1000):03d}Z"


def completion(body):
    """id, content and finish reason of a non-stream answer, or None when it is not one."""
    try:
        doc = json.loads(body)
        ch = doc["choices"][0]
        text = "".join(ch["message"].get(k) or "" for k in ("content", "reasoning", "reasoning_content"))
        return {"id": doc.get("id"), "text": text, "finish": ch.get("finish_reason")}
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return None


def metric_sum(text, family, **labels):
    """Sum of the samples of one family that carry the labels; None when the family is absent."""
    if text is None:
        return None
    total, seen = 0.0, False
    for line in text.splitlines():
        if not line.startswith(family) or line[len(family):len(family) + 1] not in ("{", " "):
            continue
        seen = True
        if all(f'{k}="{v}"' in line for k, v in labels.items()):
            try:
                total += float(line.rsplit(None, 1)[1])
            except (IndexError, ValueError):
                pass
    return total if seen else None


class Pack:
    def __init__(self, env, opts, report):
        self.url = urllib.parse.urlsplit(env["GATEWAY_URL"].strip())
        self.admin_url = urllib.parse.urlsplit((env.get("GATEWAY_ADMIN_URL") or env["GATEWAY_URL"]).strip())
        self.key = env["GATEWAY_CLIENT_KEY"].strip()
        self.admin_key = (env.get("GATEWAY_ADMIN_KEY") or "").strip()
        self.metrics_key = (env.get("GATEWAY_METRICS_KEY") or "").strip() or self.admin_key
        self.models = [m.strip() for m in (env.get("GATEWAY_MODELS") or "").split(",") if m.strip()]
        self.baseline_url = urllib.parse.urlsplit((env.get("GATEWAY_BASELINE_URL") or "").strip())
        self.baseline_key = (env.get("GATEWAY_BASELINE_CLIENT_KEY") or "").strip()
        self.chain_rpc = urllib.parse.urlsplit((env.get("GATEWAY_CHAIN_RPC") or "").strip())
        self.chain_api = urllib.parse.urlsplit((env.get("GATEWAY_CHAIN_API") or "").strip())
        self.opts, self.rep = opts, report
        self.run = time.strftime("gwreg-%Y%m%dT%H%M%SZ-", time.gmtime()) + uuid.uuid4().hex[:4]
        self.group, self.sent, self.lock = "setup", [], threading.Lock()

    def note(self, rid, body, t0, status, end, answer=b""):
        """One line of the --requests file: what the client sent and how it ended for the client."""
        try:
            doc = json.loads(body)
            model, stream = str(doc.get("model")), bool(doc.get("stream"))
        except (ValueError, AttributeError):
            model, stream = "", False
        view = (sse(answer) if stream else completion(answer)) or {}
        with self.lock:
            self.sent.append({"group": self.group, "request": rid, "model": model, "stream": stream,
                              "sent": stamp(t0), "seconds": round(time.time() - t0, 3), "status": status,
                              "end": end, "finish": view.get("finish") or None, "id": view.get("id")})

    def send(self, key, body, timeout=120, rid=None):
        rid, t0 = rid or "gwreg-" + uuid.uuid4().hex[:12], time.time()
        a = call(self.url, "POST", CHAT, key, body, timeout=timeout, rid=rid)
        self.note(rid, body, t0, a.status, ended(a.status), a.body if a.status == 200 else b"")
        return a

    def chat(self, body, key=None, **kw):
        return self.send(self.key if key is None else key, body, **kw)

    def ok_request(self, tag, model=None):
        return self.chat(chat_body(model or self.models[0], f"Reply with the word OK. [{self.run} {tag}]"))

    def metrics(self):
        if not self.metrics_key:
            return None
        a = call(self.admin_url, "GET", "/metrics", self.metrics_key, timeout=30)
        return a.body.decode("utf-8", "replace") if a.status == 200 else None

    def resolve_models(self):
        if self.models:
            return True
        a = call(self.url, "GET", "/v1/models", self.key, timeout=30)
        try:
            self.models = [m["id"] for m in json.loads(a.body)["data"]]
        except (ValueError, KeyError, TypeError):
            self.models = []
        if not self.models:
            self.rep.add("setup", "models", "FAIL", f"no model list from /v1/models: {brief(a)}")
        return bool(self.models)

    def smoke(self):
        for model in self.models:
            a = self.chat(chat_body(model, f"Reply with the word OK. [{self.run} smoke]"))
            c = completion(a.body) if a.status == 200 else None
            if c and c["text"] and c["finish"]:
                self.rep.add("smoke", f"{model} non-stream", "PASS", f"200 in {a.seconds:.1f} s, finish {c['finish']}")
            else:
                self.rep.add("smoke", f"{model} non-stream", "FAIL", brief(a))
            a = self.chat(chat_body(model, f"Reply with the word OK. [{self.run} smoke-stream]", stream=True))
            s = sse(a.body) if a.status == 200 else None
            if s and s["text"] and s["finish"] and s["done"] and "event-stream" in a.headers.get("content-type", ""):
                self.rep.add("smoke", f"{model} stream", "PASS", f"200 in {a.seconds:.1f} s, finish {s['finish']}, [DONE]")
            elif s:
                self.rep.add("smoke", f"{model} stream", "FAIL", f"200 but text={bool(s['text'])} "
                             f"finish={s['finish'] or '-'} done={s['done']} type={a.headers.get('content-type')}")
            else:
                self.rep.add("smoke", f"{model} stream", "FAIL", brief(a))

    def keys(self):
        body = chat_body(self.models[0], f"Reply with the word OK. [{self.run} keys]")
        a = self.chat(body, key="wrong-" + uuid.uuid4().hex)
        self.rep.add("keys", "wrong key", "PASS" if a.status == 401 else "FAIL", brief(a))
        a = self.send(None, body)
        self.rep.add("keys", "no key", "PASS" if a.status in (401, 403) else "FAIL", brief(a))

    def bad_client(self):
        for name, body in cases.malformed(self.models[0]).items():
            a = self.chat(body, timeout=60, rid=f"{self.run}-bad-{name}")
            if a.status in (429, 503):
                self.rep.add("bad-client", name, "SKIP", f"capacity answer, validation not reached: {brief(a)}")
            elif 400 <= a.status < 500:
                self.rep.add("bad-client", name, "PASS", brief(a))
            else:
                self.rep.add("bad-client", name, "FAIL", f"expected 4xx: {brief(a)}")
        a = self.ok_request("after-bad")
        self.rep.add("bad-client", "normal request after them", "PASS" if a.status == 200 else "FAIL", brief(a))
        n = self.opts.parallel
        with concurrent.futures.ThreadPoolExecutor(n) as pool:
            answers = list(pool.map(lambda i: self.ok_request(f"parallel-{i}"), range(n)))
        statuses = collections.Counter(a.status for a in answers)
        bad = [a for a in answers if a.status not in (200, 429)]
        self.rep.add("bad-client", f"{n} connections with one key", "FAIL" if bad else "PASS",
                     " ".join(f"{s}:{c}" for s, c in sorted(statuses.items()))
                     + (f"; {brief(bad[0])}" if bad else ""))

    def closed(self, a):
        text = a.body.decode("utf-8", "replace").lower()
        return a.status in (401, 403, 404) and not any(m in text for m in cases.ADMIN_MARKERS)

    def admin(self):
        for method, route in cases.ADMIN_ROUTES:
            body = b"{}" if method == "POST" else None
            seen, ok = [], True
            for label, key in (("no key", None), ("wrong key", "wrong-" + uuid.uuid4().hex), ("client key", self.key)):
                a = call(self.admin_url, method, route, key, body, timeout=30)
                ok = ok and self.closed(a)
                seen.append(f"{label} {a.status or a.error}")
            self.rep.add("admin", f"{method} {route} closed", "PASS" if ok else "FAIL", ", ".join(seen))
        for method, route in cases.PATH_TRICKS:
            path = self.admin_url.path.rstrip("/") + route
            a = call_path(self.admin_url, method, path, None, b"{}" if method == "POST" else None, timeout=30)
            how = str(a.status or a.error)
            if 300 <= a.status < 400 and a.headers.get("location"):
                target = urllib.parse.urlsplit(urllib.parse.urljoin(self.admin_url.geturl(), a.headers["location"]))
                a = call_path(self.admin_url, method, target.path or "/", None,
                              b"{}" if method == "POST" else None, timeout=30)
                how += f" to {target.path}: {a.status or a.error}"
            self.rep.add("admin", f"{method} {route} no bypass", "PASS" if self.closed(a) else "FAIL", how)
        if self.metrics_key:
            a = call(self.admin_url, "GET", "/metrics", self.metrics_key, timeout=30)
            good = a.status == 200 and b"devshard_" in a.body
            self.rep.add("admin", "metrics with a key", "PASS" if good else "FAIL",
                         f"{a.status}, devshard_ families {'present' if b'devshard_' in a.body else 'absent'}")
        else:
            self.rep.add("admin", "metrics with a key", "SKIP", "GATEWAY_METRICS_KEY or GATEWAY_ADMIN_KEY is not set")
        if not self.admin_key:
            for check in ("admin state with the admin key", "unknown escrow"):
                self.rep.add("admin", check, "SKIP", "GATEWAY_ADMIN_KEY is not set")
            return
        a = call(self.admin_url, "GET", "/v1/admin/state", self.admin_key, timeout=30)
        good = a.status == 200 and b"capacity" in a.body
        self.rep.add("admin", "admin state with the admin key", "PASS" if good else "FAIL",
                     f"{a.status}, capacity {'present' if b'capacity' in a.body else 'absent'}")
        a = call(self.admin_url, "GET", f"/devshard/{cases.UNKNOWN_ESCROW}/v1/state", self.admin_key, timeout=30)
        self.rep.add("admin", "unknown escrow", "PASS" if a.status == 404 else "FAIL", brief(a))

    def raw_request(self, rid, body=None):
        body = (body or chat_body(self.models[0], f"Reply with the word OK. [{rid}]", max_tokens=8)).encode()
        head = (f"POST {self.url.path.rstrip('/')}{CHAT} HTTP/1.1\r\nHost: {self.url.netloc}\r\n"
                f"Authorization: Bearer {self.key}\r\nContent-Type: application/json\r\nX-Request-Id: {rid}\r\n"
                f"Content-Length: {len(body)}\r\n\r\n").encode()
        return head, body

    def body_stall(self):
        o = self.opts
        before = metric_sum(self.metrics(), "devshard_http_requests_total", status="400")
        sock = connect(self.url, 120)
        rid, t0 = f"{self.run}-stalled", time.time()
        head, body = self.raw_request(rid)
        sock.sendall(head + body[:len(body) // 2])
        sock.settimeout(o.stall)
        try:
            first, early = sock.recv(65536), True
        except (TimeoutError, socket.timeout):
            first, early = b"", False
        sock.settimeout(120)
        try:
            if not early:
                sock.sendall(body[len(body) // 2:])
            resp = http.client.HTTPResponse(sock)
            resp.fp = Prefixed(first, sock.makefile("rb"))
            resp.begin()
            raw = resp.read()
            status, keep, text = resp.status, not resp.will_close, raw.decode("utf-8", "replace")
        except (OSError, http.client.HTTPException) as e:
            status, keep, raw, text = 0, False, b"", f"{type(e).__name__}: {e}"
        self.note(rid, body, t0, status, ended(status), raw if status == 200 else b"")
        how = "answered while the body stalled" if early else f"no answer in {o.stall:g} s"
        self.rep.add("body-stall", "stalled request refused", "PASS" if status != 200 else "FAIL",
                     f"{status or 'connection closed'}, {how}: {text[:100]}")
        bad, sent = [], 0
        for i in range(o.same):
            if not keep:
                break
            rid, t0, raw = f"{self.run}-same-{i}", time.time(), b""
            head, body = self.raw_request(rid)
            try:
                sock.sendall(head + body)
                resp = http.client.HTTPResponse(sock)
                resp.begin()
                raw = resp.read()
                status, keep = resp.status, not resp.will_close
            except (OSError, http.client.HTTPException):
                status, keep = 0, False
            self.note(rid, body, t0, status, ended(status), raw if status == 200 else b"")
            sent += 1
            if status != 200:
                bad.append(f"same connection {i + 1}: {status}")
        sock.close()
        for i in range(o.fresh):
            a = self.ok_request(f"fresh-{i}")
            if a.status != 200:
                bad.append(f"new connection {i + 1}: {brief(a)[:60]}")
        self.rep.add("body-stall", "requests after it", "FAIL" if bad else "PASS",
                     f"{sent} on the same connection{'' if keep or not o.same else ' (closed by the gateway)'}, "
                     f"{o.fresh} on new ones" + (f"; not 200: {'; '.join(bad[:5])}" if bad else ", all 200"))
        after = metric_sum(self.metrics(), "devshard_http_requests_total", status="400")
        if before is None or after is None:
            self.rep.add("body-stall", "refusal in the response counter", "SKIP",
                         "no metrics key or no devshard_http_requests_total on /metrics")
        else:
            self.rep.add("body-stall", "refusal in the response counter", "PASS" if after > before else "FAIL",
                         f'status="400" {before:g} -> {after:g}')

    def cache(self):
        before = metric_sum(self.metrics(), "devshard_gateway_cache_hits_total")
        for stream in (False, True):
            name = "stream" if stream else "non-stream"
            body = chat_body(self.models[0], f"Name one colour. [{self.run} cache-{name}]", stream=stream, max_tokens=8)
            a1, a2 = self.chat(body), self.chat(body)
            view = sse if stream else completion
            v1 = view(a1.body) if a1.status == 200 else None
            v2 = view(a2.body) if a2.status == 200 else None
            if not v1 or not v2:
                self.rep.add("cache", f"repeat {name}", "FAIL", f"first {brief(a1)[:80]}; repeat {brief(a2)[:80]}")
            elif v1["id"] and v1["id"] == v2["id"] and v1["text"] == v2["text"]:
                self.rep.add("cache", f"repeat {name}", "PASS",
                             f"the repeat has the first answer's id: from the cache in {a2.seconds:.2f} s")
            else:
                self.rep.add("cache", f"repeat {name}", "FAIL", "the repeat is a new answer: no cache hit")
        after = metric_sum(self.metrics(), "devshard_gateway_cache_hits_total")
        if before is None or after is None:
            self.rep.add("cache", "cache hit counter", "SKIP",
                         "no metrics key or no devshard_gateway_cache_hits_total on /metrics")
        else:
            self.rep.add("cache", "cache hit counter", "PASS" if after - before >= 2 else "FAIL",
                         f"{before:g} -> {after:g}")

    def stream_drop(self):
        body = chat_body(self.models[0], f"Count from 1 to 300, one number per line. [{self.run} drop]",
                         stream=True, max_tokens=512)
        conn, sock, t0 = open_conn(self.url, 120), None, time.time()
        dropped, line, status, error = False, b"", 0, ""
        try:
            conn.request("POST", self.url.path.rstrip("/") + CHAT, body=body,
                         headers={"Authorization": "Bearer " + self.key, "Content-Type": "application/json",
                                  "X-Request-Id": f"{self.run}-drop"})
            sock = conn.sock
            resp = conn.getresponse()
            status = resp.status
            if status != 200:
                error = f"the stream did not start: {status} {resp.read(120)!r}"
            for _ in range(500 if status == 200 else 0):
                line = resp.readline()
                if not line:
                    break
                if line.startswith(b"data:") and sse(line)["text"]:
                    dropped = True
                    break
        except (OSError, http.client.HTTPException) as e:
            error = f"{type(e).__name__}: {e}"
        finally:
            if sock:
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)
            conn.close()
        end = "dropped" if dropped else "cut" if error and status == 200 else ended(status)
        self.note(f"{self.run}-drop", body, t0, status, end, line if dropped else b"")
        if error:
            self.rep.add("stream-drop", "client drops mid-stream", "FAIL", error)
            return
        if not dropped:
            self.rep.add("stream-drop", "client drops mid-stream", "SKIP", "the stream ended before any content")
            return
        time.sleep(self.opts.drop_wait)
        a = self.ok_request("after-drop")
        self.rep.add("stream-drop", "client drops mid-stream", "PASS" if a.status == 200 else "FAIL",
                     f"dropped after the first content; the next request: {brief(a)[:80]}; "
                     "the cancel in the gateway log is not seen by a client")

    def open_stream(self, sock, rid, body):
        """A chat stream on the caller's socket, read the way the caller wants."""
        sock.sendall(b"".join(self.raw_request(rid, body)))
        resp = http.client.HTTPResponse(sock, method="POST")
        resp.begin()
        return resp

    def long_stream(self, model, rid, max_tokens):
        return chat_body(model, f"Count from 1 to 2000, one number per line. [{rid}]", stream=True, max_tokens=max_tokens)

    def slow_reader(self):
        o = self.opts
        for n, model in enumerate(self.models):
            check, rid = f"{model}: client stops reading for {o.slow_pause:g} s", f"{self.run}-slow-{n}"
            body = self.long_stream(model, rid, o.slow_tokens)
            sock, got, status, content, error, t0 = None, b"", 0, False, "", time.time()
            try:
                sock = connect(self.url, 120, rcvbuf=4096)
                resp = self.open_stream(sock, rid, body)
                status = resp.status
                if status == 200:
                    got, content = until_content(resp)
                    if content:
                        time.sleep(o.slow_pause)
                        got += resp.read()
                else:
                    error = resp.read(120).decode("utf-8", "replace")
            except http.client.IncompleteRead as e:
                got, error = got + e.partial, "the answer ended early"
            except (OSError, http.client.HTTPException) as e:
                error = f"{type(e).__name__}: {e}"
            finally:
                if sock:
                    shut(sock)
                    sock.close()
            view = sse(got)
            end = "refused" if status not in (0, 200) else "answered" if view["done"] else "cut" if content else "no answer"
            self.note(rid, body, t0, status, end, got)
            if not content:
                self.rep.add("slow-reader", check, "SKIP", f"the stream gave no content: {status or ''} {error}")
                continue
            size = f"{len(got)} bytes in {time.time() - t0:.0f} s"
            self.rep.add("slow-reader", check, "INFO",
                         f"the stream went on after the pause: [DONE], finish {view['finish'] or '-'}, {size}"
                         if view["done"] else f"the stream was cut: no [DONE], {size}; {error or 'closed by the gateway'}")
            time.sleep(o.drop_wait)
            a = self.ok_request(f"after-slow-{n}", model)
            self.rep.add("slow-reader", f"{model}: next request", "PASS" if a.status == 200 else "FAIL", brief(a)[:120])

    def kind(self, a, stream):
        if a.status != 200:
            return "refused"
        view = sse(a.body) if stream else completion(a.body)
        return "answered" if view and view["text"] else "empty"

    def hard_prompts(self):
        check = "build against the baseline"
        if not self.baseline_url.netloc or not self.baseline_key:
            return self.rep.add("hard-prompts", check, "SKIP", "GATEWAY_BASELINE_URL or GATEWAY_BASELINE_CLIENT_KEY is not set")
        bad = unsafe_url("GATEWAY_BASELINE_URL", self.baseline_url)
        if bad:
            return self.rep.add("hard-prompts", check, "FAIL", bad + "; nothing was sent")
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "hard-prompts.jsonl"), encoding="utf-8") as f:
            prompts = [json.loads(line) for line in f if line.strip()]
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            for prompt in prompts:
                name = prompt.pop("id")
                if prompt["model"] not in self.models:
                    prompt["model"] = self.models[0]
                counts = {"build": collections.Counter(), "baseline": collections.Counter()}
                for n in range(self.opts.hard_repeats):
                    body = json.loads(json.dumps(prompt))
                    body["messages"][-1]["content"] += f"\n[{self.run} {name} {n}]"
                    data = json.dumps(body, ensure_ascii=False).encode()
                    futures = {"build": pool.submit(self.send, self.key, data, timeout=180),
                               "baseline": pool.submit(call, self.baseline_url, "POST", CHAT, self.baseline_key, data,
                                                       timeout=180)}
                    for t, fut in futures.items():
                        counts[t][self.kind(fut.result(), prompt.get("stream"))] += 1
                detail = "; ".join(f"{t}: " + ", ".join(f"{k} {c[k]}" for k in ("answered", "empty", "refused"))
                                   for t, c in counts.items())
                self.rep.add("hard-prompts", name, "INFO",
                             f"{prompt['model']}, {self.opts.hard_repeats} each, sent at once: {detail}")

    def chain_value(self, url, route, *keys):
        for attempt in range(self.opts.chain_retries + 1):
            a = call(url, "GET", route, timeout=30)
            try:
                value = json.loads(a.body)
                for k in keys:
                    value = value[k]
                return int(value)
            except (ValueError, KeyError, TypeError, IndexError):
                if attempt == self.opts.chain_retries:
                    raise ChainError(f"{route}: {brief(a)[:80]} after {attempt + 1} tries")
                time.sleep(self.opts.chain_poll)

    def preserved_models(self, anchor):
        """Models the chain kept on inference for the PoC that starts at anchor, or None when unknown."""
        a = call(self.chain_api, "GET", "/preserved_nodes_snapshot", timeout=30)
        try:
            snap = json.loads(a.body)["snapshot"]
            if int(snap["episode_anchor_height"]) != anchor:
                return None
            return {m["model_id"] for m in snap.get("model_preserved_nodes") or []
                    if any(p.get("node_ids") for p in m.get("participants") or [])}
        except (ValueError, KeyError, TypeError):
            return None

    def height(self):
        return self.chain_value(self.chain_rpc, "/status", "result", "sync_info", "latest_block_height")

    def skip_off_inference(self, groups):
        """Leave out the models the chain took off inference for a PoC under way; False when none is left."""
        if not self.chain_rpc.netloc or not self.chain_api.netloc:
            return True
        try:
            anchor = self.chain_value(self.chain_api, "/preserved_nodes_snapshot", "snapshot", "episode_anchor_height")
            phase = sum(self.chain_value(self.chain_api, "/params", "params", "epoch_params", k) for k in PHASE) + 1
            height = self.height()
        except ChainError as e:
            self.rep.add("setup", "PoC phase", "INFO", f"cannot read the chain: {e}; every model is checked")
            return True
        if not anchor <= height < anchor + phase:
            return True
        kept = self.preserved_models(anchor)
        if kept is None:
            self.rep.add("setup", "PoC phase", "INFO", f"block {height} is in the PoC that started at block {anchor}, "
                         "but the nodes the chain kept on inference are unknown; every model is checked")
            return True
        off = [m for m in self.models if m not in kept]
        for model in off:
            for g in groups:
                self.rep.add(g, f"{model}: all checks", "SKIP", f"block {height} is in the PoC that started at block "
                             f"{anchor}, and the chain kept no node of this model on inference for it")
        self.models = [m for m in self.models if m in kept]
        return bool(self.models)

    def poc_window(self, group, check):
        """Wait until the next PoC start is poc_window seconds away; its block, or None with the reason reported."""
        o = self.opts
        target = (self.chain_value(self.chain_api, "/epoch_info", "latest_epoch", "poc_start_block_height")
                  + self.chain_value(self.chain_api, "/params", "params", "epoch_params", "epoch_length"))
        t0, h0 = time.time(), self.height()
        while True:
            time.sleep(o.chain_poll)
            h, t = self.height(), time.time()
            if h >= target:
                return self.rep.add(group, check, "SKIP", f"block {target} came before the window opened")
            if h > h0 and (target - h) * (t - t0) / (h - h0) <= o.poc_window:
                return target
            if t - t0 > o.poc_wait_max:
                return self.rep.add(group, check, "SKIP", f"block {target} not reached in {o.poc_wait_max:g} s")

    def hold(self, model, rid, live, cut, over):
        """Read one long stream until it ends or its socket is shut from outside; None when over came before the send."""
        body, t0, got, status, sock = self.long_stream(model, rid, self.opts.drop_tokens), time.time(), b"", 0, None
        try:
            sock = connect(self.url, 120)
            with self.lock:
                if over.is_set():
                    return None
                live[rid] = sock
            resp = self.open_stream(sock, rid, body)
            status = resp.status
            if status == 200:
                for line in iter(resp.readline, b""):
                    got += line
        except (OSError, http.client.HTTPException, ValueError):
            pass
        finally:
            with self.lock:
                live.pop(rid, None)
            if sock:
                sock.close()
        view = sse(got)
        end = ("refused" if status not in (0, 200) else "answered" if view["done"] else "dropped" if rid in cut else
               "cut" if status else "no answer")
        self.note(rid, body, t0, status, end, got)
        return "waiting" if end == "dropped" and not status else end, bool(view["text"]), view["finish"]

    def poc_drop(self):
        o, check = self.opts, "client drops its streams at the PoC start"
        if not self.chain_rpc.netloc or not self.chain_api.netloc:
            return self.rep.add("poc-drop", check, "SKIP", "GATEWAY_CHAIN_RPC or GATEWAY_CHAIN_API is not set")
        models, live, cut, held, sent, start = self.models, {}, set(), [], [], None
        over = threading.Event()
        try:
            target = self.poc_window("poc-drop", check)
            if target is None:
                return
            limit = time.time() + 10 * o.poc_window
            with concurrent.futures.ThreadPoolExecutor(64) as pool:
                try:
                    opened, at = 0.0, self.height()
                    while at < target - o.drop_lead and time.time() < limit:
                        if time.time() - opened >= o.poc_interval:
                            opened = time.time()
                            for m in models:
                                if sum(not f.done() for mm, f in held if mm == m) < o.drop_streams:
                                    held.append((m, pool.submit(self.hold, m, f"{self.run}-pocdrop-{len(held)}", live, cut,
                                                                over)))
                        time.sleep(min(0.5, o.poc_interval))
                        at = self.height()
                    dropped = time.time()
                finally:
                    with self.lock:
                        over.set()
                        cut.update(live)
                        for sock in live.values():
                            shut(sock)
                while start is None or time.time() - start < o.poc_window:
                    tick = time.time()
                    if start is None and self.height() >= target:
                        start = tick = time.time()
                    if start is None and tick > limit:
                        return self.rep.add("poc-drop", check, "FAIL", f"the chain did not reach block {target}")
                    sent += [(tick, m, pool.submit(self.ok_request, f"after-poc-drop-{len(sent)}", m)) for m in models]
                    time.sleep(max(0.0, o.poc_interval - (time.time() - tick)))
        except ChainError as e:
            return self.rep.add("poc-drop", check, "FAIL", f"cannot read the chain: {e}")
        clock, preserved = time.strftime("%H:%M:%S", time.gmtime(start)), self.preserved_models(target)
        for model in models:
            streams = [r for r in (f.result() for m, f in held if m == model) if r]
            ends = collections.Counter(end for end, _, _ in streams)
            content = sum(end == "dropped" and text for end, text, _ in streams)
            aborted = sum(finish == "abort" for _, _, finish in streams)
            got = [(t, f.result()) for t, m, f in sent if m == model]
            later = [a for t, a in got if t >= start and t - dropped >= o.drop_wait]
            refused = sum(b"no escrow capacity" in a.body.lower() for _, a in got)
            before, after = (" ".join(f"{k}:{c}" for k, c in sorted(collections.Counter(
                a.status for t, a in got if (t < start) == early).items())) or "none" for early in (True, False))
            detail = (f"block {target} at {clock} UTC; {start - dropped:.1f} s before it, at block {at}: "
                      f"{ends['dropped']} open streams dropped ({content} with content), {ends['waiting']} waiting, "
                      f"{ends['answered']} ended ({aborted} abort), "
                      f"{sum(ends[k] for k in ('refused', 'cut', 'no answer'))} failed; requests "
                      f"before the start {before}, {o.poc_window:g} s after it {after}; no escrow capacity: {refused}")
            if preserved is not None and model not in preserved:
                verdict, detail = "SKIP", detail + "; the chain kept no node of this model for this PoC"
            elif not ends["dropped"]:
                verdict, detail = "SKIP", detail + "; no stream was open at the drop"
            else:
                verdict = "PASS" if any(a.status == 200 for a in later) and not refused else "FAIL"
                detail += "" if verdict == "PASS" else "; no 200 after the start" if not refused else ""
            self.rep.add("poc-drop", f"{model}: {check}", verdict, detail)

    def poc_start(self):
        o, check = self.opts, "no escrow capacity around the PoC start"
        if not self.chain_rpc.netloc or not self.chain_api.netloc:
            return self.rep.add("poc-start", check, "SKIP", "GATEWAY_CHAIN_RPC or GATEWAY_CHAIN_API is not set")
        models = self.models
        try:
            target = self.poc_window("poc-start", check)
            if target is None:
                return
            sent, seen, started = [], None, time.time()
            with concurrent.futures.ThreadPoolExecutor(64) as pool:
                while seen is None or time.time() - seen < o.poc_window:
                    tick = time.time()
                    sent += [(tick, m, pool.submit(self.ok_request, f"poc-{len(sent)}-{m}", m)) for m in models]
                    if seen is None and self.height() >= target:
                        seen = time.time()
                    if seen is None and time.time() - started > 10 * o.poc_window:
                        return self.rep.add("poc-start", check, "FAIL", f"the chain did not reach block {target}")
                    time.sleep(max(0.0, o.poc_interval - (time.time() - tick)))
            answers = [(t < seen, m, a.result()) for t, m, a in sent if abs(t - seen) <= o.poc_window]
        except ChainError as e:
            return self.rep.add("poc-start", check, "FAIL", f"cannot read the chain: {e}")
        at = time.strftime("%H:%M:%S", time.gmtime(seen))
        preserved = self.preserved_models(target)
        for model in models:
            parts, refused, served = [], 0, 0
            for before, label in ((True, "before"), (False, "after")):
                got = [a for b, m, a in answers if m == model and b == before]
                refused += sum(b"no escrow capacity" in a.body.lower() for a in got)
                served = sum(a.status == 200 for a in got)
                statuses = " ".join(f"{s}:{c}" for s, c in sorted(collections.Counter(a.status for a in got).items()))
                parts.append(f"{label} {statuses or 'none'}")
            detail = (f"block {target} at {at} UTC, {o.poc_window:g} s each side: {'; '.join(parts)}; "
                      f"no escrow capacity: {refused}")
            if preserved is not None and model not in preserved:
                verdict, detail = "SKIP", detail + "; the chain kept no node of this model on inference for this PoC"
            else:
                verdict = "PASS" if served and not refused else "FAIL"
                detail += ("" if served else "; no request got 200 after the start")
                detail += "" if preserved else "; preserved nodes unknown"
            self.rep.add("poc-start", f"{model}: {check}", verdict, detail)


class Prefixed:
    """Bytes already read from the socket, then the socket file."""

    def __init__(self, first, fp):
        self.first, self.fp = first, fp

    def _take(self, n):
        n = len(self.first) if n is None or n < 0 else min(n, len(self.first))
        out, self.first = self.first[:n], self.first[n:]
        return out

    def read(self, n=-1):
        out = self._take(n)
        if n is None or n < 0:
            return out + self.fp.read()
        return out + (self.fp.read(n - len(out)) if len(out) < n else b"")

    def readline(self, limit=-1):
        i = self.first.find(b"\n")
        if i >= 0 and (limit < 0 or i < limit):
            return self._take(i + 1)
        out = self._take(-1 if limit < 0 else limit)
        if limit >= 0 and len(out) >= limit:
            return out
        return out + self.fp.readline(-1 if limit < 0 else limit - len(out))

    def readinto(self, b):
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)

    def close(self):
        self.fp.close()


def unsafe_url(name, url):
    """Why keys may not be sent to this address, or an empty string."""
    if url.scheme == "https" and url.hostname:
        return ""
    if url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost", "::1"):
        return ""
    return f"{name} must start with https:// (http:// only for a local stub on 127.0.0.1)"


def run(env, groups, opts):
    rep = Report([env.get(k, "").strip() for k in
                  ("GATEWAY_CLIENT_KEY", "GATEWAY_ADMIN_KEY", "GATEWAY_METRICS_KEY", "GATEWAY_BASELINE_CLIENT_KEY")])
    if not env.get("GATEWAY_URL", "").strip() or not env.get("GATEWAY_CLIENT_KEY", "").strip():
        for g in groups:
            rep.add(g, "all checks", "SKIP", "GATEWAY_URL or GATEWAY_CLIENT_KEY is not set: no gateway to check")
        return rep
    pack = Pack(env, opts, rep)
    bad = unsafe_url("GATEWAY_URL", pack.url) or unsafe_url("GATEWAY_ADMIN_URL", pack.admin_url)
    if bad:
        rep.add("setup", "gateway address", "FAIL", bad + "; nothing was sent")
        return rep
    if not pack.resolve_models():
        return rep
    models, rest = pack.models, [g for g in groups if g not in AT_POC]
    rep.requests = pack.sent
    if rest and pack.skip_off_inference(rest):
        for g in rest:
            pack.group = g
            getattr(pack, g.replace("-", "_"))()
    for g in groups:
        if g in AT_POC:
            pack.models, pack.group = models, g
            getattr(pack, g.replace("-", "_"))()
    return rep


def markdown(rep):
    c = rep.counts()
    lines = [f"PASS {c['PASS']}, FAIL {c['FAIL']}, SKIP {c['SKIP']}, INFO {c['INFO']}", "",
             "| Verdict | Group | Check | Detail |", "|---|---|---|---|"]
    for r in rep.rows:
        detail = r["detail"].replace("|", "\\|")
        lines.append(f"| {r['verdict']} | {r['group']} | {r['check']} | {detail} |")
    return "\n".join(lines) + "\n"


def main(argv=None, env=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--group", action="append", choices=GROUPS,
                    help="run only these groups; default all but slow-reader, poc-start and poc-drop")
    ap.add_argument("--report", help="JSON report file")
    ap.add_argument("--requests", help="JSON lines file: every chat request of the run and how it ended")
    ap.add_argument("--markdown", help="append a Markdown table to this file")
    ap.add_argument("--stall", type=float, default=40, help="seconds the stalled body waits")
    ap.add_argument("--same", type=int, default=3, help="requests on the stalled connection")
    ap.add_argument("--fresh", type=int, default=20, help="requests on new connections after the stall")
    ap.add_argument("--parallel", type=int, default=8, help="connections at once with one key")
    ap.add_argument("--drop-wait", type=float, default=2, help="seconds between the drop and the next request")
    ap.add_argument("--hard-repeats", type=int, default=50, help="sends of each hard prompt to each build")
    ap.add_argument("--poc-window", type=float, default=30, help="seconds before and after the PoC start")
    ap.add_argument("--poc-interval", type=float, default=3,
                    help="seconds between rounds of requests, one to each model, around the PoC start")
    ap.add_argument("--slow-pause", type=float, default=30, help="seconds the slow reader does not read")
    ap.add_argument("--slow-tokens", type=int, default=2048, help="max_tokens of the slow reader's stream")
    ap.add_argument("--drop-streams", type=int, default=4, help="streams per model kept open before the PoC start")
    ap.add_argument("--drop-tokens", type=int, default=2048, help="max_tokens of a stream held for the drop")
    ap.add_argument("--drop-lead", type=int, default=1, help="blocks before the PoC start at which the streams are dropped")
    ap.add_argument("--poc-wait-max", type=float, default=10800, help="longest wait for the next PoC start, s")
    ap.add_argument("--chain-poll", type=float, default=3, help="seconds between chain height reads")
    ap.add_argument("--chain-retries", type=int, default=10, help="failed chain reads in a row before FAIL")
    opts = ap.parse_args(argv)
    env = os.environ if env is None else env
    groups = opts.group or list(DEFAULT_GROUPS)
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    rep = run(env, groups, opts)
    c = rep.counts()
    print(f"PASS {c['PASS']}  FAIL {c['FAIL']}  SKIP {c['SKIP']}  INFO {c['INFO']}")
    if opts.report:
        with open(opts.report, "w") as f:
            json.dump({"started": started, "finished": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                       "groups": groups, "counts": dict(c), "results": rep.rows}, f, indent=1)
    if opts.requests:
        with open(opts.requests, "w") as f:
            f.writelines(rep.clean(json.dumps(r)) + "\n" for r in rep.requests)
    if opts.markdown:
        with open(opts.markdown, "a") as f:
            f.write(markdown(rep))
    return 1 if c["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
