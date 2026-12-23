#!/usr/bin/env python3
"""What the gateway charged for the requests of a pack run: its log joined with dumps of its accounting ledger.

Usage: charges.py --log GATEWAY_LOG[.gz] ... --dump LEDGER.sql[.gz] ... --requests FILE [--json FILE]
       charges.py --log ... --dump ... --key-id ID --from UTC --to UTC
The log gives each request of the client key its outcome and its nonces; the ledger gives what each nonce
reserved and cost. With --requests the key and the time are taken from the run, and each request gets its group.
"""
import argparse, collections, datetime, gzip, json, re, sqlite3, sys

ANSWER_ID = re.compile(r"devshard-(\d+)-(\d+)$")
REFUSALS = {"request refused": "refused", "gateway limiter turned a request away": "limiter"}
NO_BODY = "request body not received"


def opened(path):
    return gzip.open(path, "rt", errors="replace") if path.endswith(".gz") else open(path, errors="replace")


def instant(text):
    whole, _, fraction = text.rstrip("Z").partition(".")
    at = datetime.datetime.strptime(whole, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)
    return at + datetime.timedelta(seconds=float("0." + fraction) if fraction else 0)


def read_log(paths):
    """Requests by gateway id, and the nonces each of them took."""
    requests, nonces = {}, collections.defaultdict(set)
    for path in paths:
        with opened(path) as f:
            try:
                for line in f:
                    start = line.find("{")
                    if start < 0:
                        continue
                    try:
                        d = json.loads(line[start:])
                    except ValueError:
                        continue
                    msg, rid = d.get("msg") or "", d.get("request")
                    if not rid:
                        continue
                    if msg in ("nonce committed", "attempt finished") and "nonce" in d:
                        nonces[rid].add((str(d["escrow"]), int(d["nonce"])))
                    elif msg == "request finished":
                        outcome = d.get("outcome", "") + (f": {d['error']}" if d.get("error") else "")
                        requests[rid] = {"time": d["time"], "key": d.get("api_key_id"), "model": d.get("model"),
                                         "outcome": outcome}
                    elif msg.startswith(NO_BODY):
                        requests[rid] = {"time": d["time"], "key": d.get("api_key_id"), "model": None,
                                         "outcome": f"body not received {d.get('status')}{msg[len(NO_BODY):]}"}
                    elif msg in REFUSALS:
                        requests[rid] = {"time": d["time"], "key": d.get("api_key_id"), "model": d.get("model"),
                                         "outcome": " ".join(str(v) for v in (REFUSALS[msg], d.get("status")) if v)
                                         + f": {d.get('reason')}"}
            except (EOFError, OSError):
                pass
    return requests, nonces


def read_dumps(paths):
    """(escrow, nonce) -> its cost row and terminal; a later dump replaces an earlier one."""
    costs = {}
    for path in paths:
        conn = sqlite3.connect(":memory:")
        with opened(path) as f:
            conn.executescript(f.read())
        terminal = {(r[0], r[1]): f"{r[2]} {r[3]}".strip() for r in conn.execute(
            "select escrow_id, nonce, usage, terminal from accounting_nonces")}
        for e, n, reserved, actual, inp, out, status in conn.execute(
                "select escrow_id, nonce, reserved, actual, input, output, status from accounting_costs"):
            costs[(e, n)] = {"reserved": reserved, "charged": actual, "input": inp, "output": out, "status": status,
                             "nonce": terminal.get((e, n), "")}
    return costs


def spans(sent):
    """Time each group of the run took, for the requests that got no answer id; the next group may start within it."""
    out = {}
    for r in sent:
        a = instant(r["sent"])
        b = a + datetime.timedelta(seconds=r["seconds"] + 1)
        lo, hi = out.get(r["group"], (a, b))
        out[r["group"]] = (min(lo, a), max(hi, b))
    return out


def charges(requests, nonces, costs, sent=None, key=None, since=None, until=None):
    by_nonce = {n: rid for rid, ns in nonces.items() for n in ns}
    group_of, pack_of = {}, {}
    for r in sent or []:
        m = ANSWER_ID.match(r.get("id") or "")
        rid = by_nonce.get((m[1], int(m[2]))) if m else None
        if rid:
            group_of[rid], pack_of[rid] = r["group"], r
    if sent:
        keys = collections.Counter(requests[rid]["key"] for rid in group_of if rid in requests)
        if not keys:
            raise SystemExit("no request of the run is in the log: no answer id of the run matches a nonce of the log")
        key, groups = keys.most_common(1)[0][0], spans(sent)
        since, until = min(a for a, _ in groups.values()), max(b for _, b in groups.values())
    rows, streams = collections.OrderedDict(), []
    for rid, req in sorted(requests.items(), key=lambda kv: kv[1]["time"]):
        at = instant(req["time"])
        if req["key"] != key or (rid not in group_of and ((since and at < since) or (until and at > until))):
            continue
        around = [(a, g) for g, (a, b) in groups.items() if a <= at <= b] if sent else []
        group = group_of.get(rid) or (max(around)[1] if around else "-")
        took = sorted(nonces.get(rid, ()))
        found = [costs[n] for n in took if n in costs]
        row = rows.setdefault((group, req["outcome"]), collections.Counter())
        row.update(requests=1, nonces=len(took), in_ledger=len(found), reserved=sum(c["reserved"] for c in found),
                   charged=sum(c["charged"] for c in found), output=sum(c["output"] for c in found))
        pack = pack_of.get(rid)
        if pack and (pack["end"] in ("dropped", "cut") or pack["group"] == "slow-reader"):
            streams.append({"group": group, "request": pack["request"], "end": pack["end"], "outcome": req["outcome"],
                            "nonces": [f"{e}-{n}" for e, n in took], "in_ledger": len(found),
                            "reserved": sum(c["reserved"] for c in found), "charged": sum(c["charged"] for c in found),
                            "output": sum(c["output"] for c in found),
                            "ledger": "; ".join(f"{c['nonce']} status {c['status']}" for c in found)})
    table = [{"group": g, "outcome": o, **{k: c[k] for k in
              ("requests", "nonces", "in_ledger", "reserved", "charged", "output")}} for (g, o), c in rows.items()]
    return {"key_id": key, "from": since.isoformat() if since else None, "to": until.isoformat() if until else None,
            "outcomes": table, "streams": streams,
            "not_in_log": sum(1 for r in sent or [] if r.get("id") and ANSWER_ID.match(r["id"])
                              and by_nonce.get((ANSWER_ID.match(r["id"])[1], int(ANSWER_ID.match(r["id"])[2]))) is None)}


def markdown(doc):
    out = ["# Charged for the requests of the run", "",
           f"Client key `{doc['key_id']}`, {doc['from']} to {doc['to']}. Amounts are sums of the ledger rows of the "
           "nonces a request took; a nonce not in the dumps counts as 0, see the two nonce columns.", "",
           "| Group | Gateway outcome | Requests | Nonces | Nonces in the ledger | Reserved, ngonka | Charged, ngonka "
           "| Output tokens |",
           "|---|---|---:|---:|---:|---:|---:|---:|"]
    out += [f"| {r['group']} | {r['outcome'].replace('|', '/')} | {r['requests']} | {r['nonces']} | {r['in_ledger']} | "
            f"{r['reserved']} | {r['charged']} | {r['output']} |" for r in doc["outcomes"]]
    if not doc["outcomes"]:
        out += ["| - | no request of this key in the log | 0 | 0 | 0 | 0 | 0 | 0 |"]
    if doc["streams"]:
        out += ["", "## Streams the client dropped or read slowly", "",
                "| Group | Request | For the client | Gateway outcome | Nonces | In the ledger | Reserved, ngonka "
                "| Charged, ngonka | Output tokens | Ledger rows |", "|---|---|---|---|---|---:|---:|---:|---:|---|"]
        out += [f"| {s['group']} | {s['request']} | {s['end']} | {s['outcome']} | {', '.join(s['nonces']) or '-'} | "
                f"{s['in_ledger']} | {s['reserved']} | {s['charged']} | {s['output']} | {s['ledger'] or '-'} |"
                for s in doc["streams"]]
    if doc["not_in_log"]:
        out += ["", f"{doc['not_in_log']} answered requests of the run are not in the log."]
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--log", action="append", required=True, help="gateway log, JSON lines, .gz or not; repeatable")
    ap.add_argument("--dump", action="append", required=True, help="ledger dump of snapshots.sh; repeatable")
    ap.add_argument("--requests", help="the --requests file of the pack run")
    ap.add_argument("--key-id", help="api_key_id of the log, when there is no --requests file")
    ap.add_argument("--from", dest="since", help="UTC start, with --key-id")
    ap.add_argument("--to", dest="until", help="UTC end, with --key-id")
    ap.add_argument("--json", help="write the tables as JSON here")
    o = ap.parse_args(argv)
    if not o.requests and not o.key_id:
        ap.error("give --requests or --key-id")
    sent = None
    if o.requests:
        with open(o.requests) as f:
            sent = [json.loads(line) for line in f if line.strip()]
    requests, nonces = read_log(o.log)
    doc = charges(requests, nonces, read_dumps(o.dump), sent, o.key_id,
                  instant(o.since) if o.since else None, instant(o.until) if o.until else None)
    if o.json:
        with open(o.json, "w") as f:
            json.dump(doc, f, indent=1)
    sys.stdout.write(markdown(doc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
