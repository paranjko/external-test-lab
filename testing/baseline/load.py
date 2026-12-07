#!/usr/bin/env python3
"""Open-loop load through an OpenAI-compatible gateway in fixed rate steps.

Every request is a dataset row with a unique tag appended to its last message, so no answer can come from a cache.
Each request is written to requests.jsonl with its timings, status, error class and token counts.

load.py --base URL --key-file F --model M --dataset D --stages 4:4m,8:4m --out DIR [--max-tokens N]
"""
import argparse, hashlib, http.client, json, os, random, re, ssl, sys, threading, time, urllib.parse

parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
parser.add_argument("--base", required=True, help="gateway base URL, e.g. https://host/gateway/v6")
parser.add_argument("--key-file", required=True)
parser.add_argument("--model", required=True)
parser.add_argument("--dataset", required=True, help="JSONL with messages per row")
parser.add_argument("--stages", required=True, help="rps:duration list, e.g. 4:4m,8:4m")
parser.add_argument("--out", required=True)
parser.add_argument("--max-tokens", type=int, help="override max_tokens of every row")
parser.add_argument("--timeout", type=float, default=180)
parser.add_argument("--max-in-flight", type=int, default=1024)
parser.add_argument("--seed", type=int, default=42)
args = parser.parse_args()


def seconds(text):
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([smh])", text)
    if not m:
        sys.exit(f"bad duration {text}")
    return float(m[1]) * {"s": 1, "m": 60, "h": 3600}[m[2]]


stages = []
for part in args.stages.split(","):
    rps, dur = part.split(":")
    stages.append((float(rps), seconds(dur)))

key = open(args.key_file, encoding="utf-8").readline().strip()
raw = open(args.dataset, "rb").read()
rows = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
order = list(range(len(rows)))
random.Random(args.seed).shuffle(order)
url = urllib.parse.urlparse(args.base.rstrip("/") + "/v1/chat/completions")
run_id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
os.makedirs(args.out, exist_ok=False)
json.dump({"run_id": run_id, "base": args.base, "model": args.model, "stages": stages, "max_tokens": args.max_tokens,
           "timeout": args.timeout, "max_in_flight": args.max_in_flight, "seed": args.seed, "dataset": args.dataset,
           "dataset_sha256": hashlib.sha256(raw).hexdigest(), "rows": len(rows), "stream": True},
          open(os.path.join(args.out, "run.json"), "w"), indent=2)
log = open(os.path.join(args.out, "requests.jsonl"), "w", encoding="utf-8")
lock = threading.Lock()
in_flight = 0
ctx = ssl.create_default_context()


def write(rec):
    with lock:
        log.write(json.dumps(rec) + "\n")
        log.flush()


def body_for(n):
    row = rows[order[n % len(rows)]]
    messages = json.loads(json.dumps(row["messages"]))
    messages[-1]["content"] += f"\n[req:{run_id}-{n}]"
    # Sampling parameters of the row are not sent: the baseline fixes the request shape.
    return {"model": args.model, "messages": messages, "stream": True, "stream_options": {"include_usage": True},
            "max_tokens": args.max_tokens or row.get("max_tokens", 256)}, order[n % len(rows)]


def one(n, stage):
    global in_flight
    body, row = body_for(n)
    rec = {"n": n, "stage": stage, "row": row, "max_tokens": body["max_tokens"], "start": time.time()}
    t0 = time.monotonic()
    try:
        conn = (http.client.HTTPSConnection(url.hostname, url.port or 443, timeout=args.timeout, context=ctx)
                if url.scheme == "https" else http.client.HTTPConnection(url.hostname, url.port or 80, timeout=args.timeout))
        conn.request("POST", url.path, json.dumps(body), {"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        sock = conn.sock
        resp = conn.getresponse()
        rec["status"] = resp.status
        rec["headers_s"] = time.monotonic() - t0
        if resp.status != 200:
            rec["error"] = f"http_{resp.status}"
            rec["detail"] = resp.read(300).decode("utf-8", "replace")
        else:
            got_done = False
            while True:
                remaining = args.timeout - (time.monotonic() - t0)
                if remaining <= 0:
                    rec["error"] = "timeout"
                    break
                sock.settimeout(remaining)
                line = resp.readline()
                if not line:
                    break
                line = line.strip()
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    if time.monotonic() - t0 > args.timeout:
                        rec["error"] = "timeout"
                    else:
                        got_done = True
                    break
                chunk = json.loads(data)
                if chunk.get("error"):
                    rec["error"] = "stream_error"
                    rec["detail"] = json.dumps(chunk["error"])[:300]
                    break
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if "first_token_s" not in rec and (delta.get("content") or delta.get("reasoning")
                                                       or delta.get("reasoning_content")):
                        rec["first_token_s"] = time.monotonic() - t0
                    if "first_content_s" not in rec and delta.get("content"):
                        rec["first_content_s"] = time.monotonic() - t0
                    if choice.get("finish_reason"):
                        rec["finish"] = choice["finish_reason"]
                if chunk.get("usage"):
                    rec["prompt_tokens"] = chunk["usage"].get("prompt_tokens")
                    rec["completion_tokens"] = chunk["usage"].get("completion_tokens")
            if not got_done and "error" not in rec:
                rec["error"] = "stream_cut"
        conn.close()
    except TimeoutError:
        rec["error"] = "timeout"
    except (OSError, http.client.HTTPException) as exc:
        rec["error"] = "transport"
        rec["detail"] = f"{type(exc).__name__}: {exc}"[:300]
    except ValueError as exc:
        rec["error"] = "bad_stream"
        rec["detail"] = str(exc)[:300]
    rec["total_s"] = time.monotonic() - t0
    write(rec)
    with lock:
        in_flight -= 1


n = 0
t_start = time.monotonic()
offset = 0.0
for i, (rps, dur) in enumerate(stages):
    print(f"{time.strftime('%H:%M:%S', time.gmtime())} stage {i}: {rps:g} rps for {dur:g}s", flush=True)
    count = int(round(rps * dur))
    for k in range(count):
        due = t_start + offset + k / rps
        delay = due - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        with lock:
            full = in_flight >= args.max_in_flight
            if not full:
                in_flight += 1
        if full:
            write({"n": n, "stage": i, "start": time.time(), "error": "dropped", "total_s": 0})
        else:
            threading.Thread(target=one, args=(n, i), daemon=True).start()
        n += 1
    offset += dur
    sleep_to = t_start + offset - time.monotonic()
    if sleep_to > 0:
        time.sleep(sleep_to)

print(f"{time.strftime('%H:%M:%S', time.gmtime())} sent {n}, waiting for {in_flight} in flight", flush=True)
deadline = time.monotonic() + args.timeout + 10
while in_flight > 0 and time.monotonic() < deadline:
    time.sleep(1)
log.close()
print(f"{time.strftime('%H:%M:%S', time.gmtime())} done, {in_flight} still open", flush=True)
