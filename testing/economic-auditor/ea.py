#!/usr/bin/env python3
"""Economic Auditor: per escrow, whether the gateway accounting balances and matches its settlement on chain.

`check` reads the accounting dumps, health lines and saved settlements of a run folder of
snapshots.sh; `fetch` saves the escrow creations and settlements from the chain. See README.md.
"""
import argparse
import collections
import datetime
import glob
import gzip
import json
import os
import re
import sqlite3
import sys
import urllib.parse
import urllib.request

DUMP = re.compile(r"^(?P<host>.+)-accounting(?:-e\d+)?-(?P<md>\d{4})-(?P<hm>\d{4})\.sql\.gz$")
HEALTH = re.compile(
    r"^\S+ health (?P<host>\S+) restarts/started/status=\S+ (?P<started>\S+) \S+ .*"
    r"\| image (?P<ref>\S+) (?P<id>\S+)\s*$"
)
SETTLEMENTS = "settlements.jsonl"
STATUS_NAMES = ("pending", "started", "finished", "challenged", "validated", "invalidated", "timed out")
ORDER = ("FAIL", "PENDING", "INCONCLUSIVE", "PASS")
UNKNOWN = "unknown"


def utc(text):
    head, _, frac = text.rstrip("Z").partition(".")
    t = datetime.datetime.fromisoformat(head[:19]).replace(tzinfo=datetime.timezone.utc)
    return t + datetime.timedelta(microseconds=int((frac + "00000")[:6])) if frac else t


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


def money(n):
    return f"{n:+,}" if n else "0"


class Dump:
    """One accounting.db dump: escrows, folded slot money and the costs of nonces still held."""

    def __init__(self, path, host, conn):
        self.path, self.host = path, host
        updated = dict(conn.execute("select key, value from accounting_meta")).get("updated_at")
        m = DUMP.match(os.path.basename(path))
        ref = utc(updated) if updated else datetime.datetime.fromtimestamp(os.path.getmtime(path), datetime.timezone.utc)
        times = []
        for year in (ref.year - 1, ref.year, ref.year + 1):
            try:
                times.append(datetime.datetime.strptime(f"{year}{m['md']}{m['hm']}", "%Y%m%d%H%M").replace(
                    tzinfo=datetime.timezone.utc))
            except ValueError:
                pass
        self.time = min(times, key=lambda t: abs(t - ref))
        slots = collections.Counter(r[0] for r in conn.execute("select escrow_id from accounting_slots"))
        finalize = dict(conn.execute("select escrow_id, sum(count) from accounting_service_nonces "
                                     "where purpose = 'finalize' group by escrow_id"))
        self.escrows = {
            r[0]: {"model": r[1], "epoch": r[2], "retired": bool(r[3]), "slots": slots.get(r[0], 0),
                   "latest_nonce": r[4], "fee_per_nonce": r[5], "finalize_nonces": finalize.get(r[0], 0)}
            for r in conn.execute("select escrow_id, model, creation_epoch, retired, latest_nonce, fee_per_nonce "
                                  "from accounting_escrows")
        }
        self.money = collections.defaultdict(dict)
        for e, slot, reserved, actual, refunded in conn.execute(
                "select escrow_id, slot_id, reserved_cost, actual_cost, refunded_cost from accounting_money"):
            self.money[e][slot] = (reserved, actual, refunded)
        self.costs = collections.defaultdict(dict)
        for e, nonce, reserved, actual, status in conn.execute(
                "select escrow_id, nonce, reserved, actual, status from accounting_costs"):
            self.costs[e][nonce] = (reserved, actual, status)

    def final(self, escrow):
        return self.escrows[escrow]["retired"] and not self.costs.get(escrow)


def read_dumps(run):
    dumps, unreadable, seen = collections.defaultdict(list), [], set()
    for path in sorted(glob.glob(os.path.join(run, "*-accounting-*.sql.gz"))):
        m = DUMP.match(os.path.basename(path))
        if not m:
            continue
        key = (m["host"], m["md"], m["hm"])
        if key in seen:
            unreadable.append((os.path.basename(path), "a second dump of the same host and minute"))
            continue
        try:
            conn = sqlite3.connect(":memory:")
            with gzip.open(path, "rt") as f:
                conn.executescript(f.read())
            dump = Dump(path, m["host"], conn)
        except (OSError, EOFError, sqlite3.Error, ValueError) as err:
            unreadable.append((os.path.basename(path), str(err).splitlines()[0][:80]))
            continue
        seen.add(key)
        dumps[m["host"]].append(dump)
    for host in dumps:
        dumps[host].sort(key=lambda d: d.time)
    return dumps, unreadable


def read_builds(run, builds_file):
    """Change points per host: (since, build). Health lines give the image a container started with."""
    points = collections.defaultdict(set)
    for path in glob.glob(os.path.join(run, "*.log")):
        with open(path, errors="replace") as f:
            for line in f:
                m = HEALTH.match(line)
                if m:
                    points[m["host"]].add((utc(m["started"]), f"{m['ref']} {m['id']}"))
    if builds_file:
        with open(builds_file) as f:
            for line in f:
                parts = line.rstrip("\n").split("\t")
                if len(parts) == 3 and not line.startswith("#"):
                    points[parts[0]].add((utc(parts[1]), parts[2]))
    return {host: sorted(p) for host, p in points.items()}


def builds_during(points, start, end):
    """Builds that ran from start to end; None stands for a stretch no record covers."""
    before = [b for t, b in points if t <= start]
    seen = [before[-1] if before else None]
    seen += [b for t, b in points if start < t <= end]
    return list(dict.fromkeys(seen))


def build_label(builds):
    known = [b for b in builds if b]
    if not known:
        return UNKNOWN
    if len(known) > 1:
        return "mixed: " + ", ".join(sorted(known))
    return known[0] if builds[0] else f"{known[0]}, start unknown"


def read_settlements(run):
    latest = {}
    path = os.path.join(run, SETTLEMENTS)
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                if line.strip():
                    row = json.loads(line)
                    latest[row["escrow_id"]] = row
    return latest


def chain_side(row, epoch):
    """The creation and the settlements on chain that belong to this escrow, or the reason there are none."""
    if row is None:
        return None, "chain not read"
    created = [c for c in row.get("created", []) if str(c.get("epoch")) == str(epoch)]
    if row.get("created") and not created:
        return None, "the escrow with this id on chain is of another epoch"
    settled = row.get("settled", [])
    if created:
        settled = [s for s in settled if int(s["height"]) > int(created[0]["height"])]
    return {"created": created[0] if created else None, "settled": settled, "read_at": row["read_at"]}, None


def audit_escrow(host, escrow, dumps, chain_row, points):
    present = [d for d in dumps if escrow in d.escrows]
    last = present[-1]
    meta = last.escrows[escrow]
    final = last.final(escrow)
    dropped = not final and any(d.time > last.time and escrow not in d.escrows for d in dumps)
    slots = []
    for slot, (reserved, actual, refunded) in sorted(last.money.get(escrow, {}).items()):
        slots.append({"slot": slot, "reserved": reserved, "spent": actual, "refunded": refunded,
                      "difference": actual + refunded - reserved})
    open_nonces = len(last.costs.get(escrow, {}))
    eco1 = {"difference": sum(s["difference"] for s in slots), "dump": iso(last.time)}
    if any(s["difference"] for s in slots):
        eco1["status"] = "FAIL"
    elif final:
        eco1["status"] = "PASS"
    elif dropped:
        eco1.update(status="INCONCLUSIVE", note="the gateway dropped the escrow before its final state was dumped")
    else:
        eco1.update(status="PENDING",
                    note=f"{open_nonces} nonces still open" if open_nonces else "the escrow is not retired yet")

    chain, reason = chain_side(chain_row, meta["epoch"])
    created = chain and chain["created"]
    settled = chain and len(chain["settled"]) == 1 and chain["settled"][0]
    if chain is None:
        wait = {"status": "INCONCLUSIVE", "note": reason}
    elif not chain["settled"]:
        wait = {"status": "PENDING", "note": f"not settled on chain at {chain['read_at']}"}
    elif not settled:
        wait = {"status": "INCONCLUSIVE", "note": f"settled {len(chain['settled'])} times on chain"}
    elif dropped:
        wait = {"status": "INCONCLUSIVE", "note": "the gateway dropped the escrow before its final state was dumped"}
    elif not final:
        wait = {"status": "PENDING", "note": f"the gateway accounting is not final in the last dump, {iso(last.time)}"}
    else:
        wait = None

    spent = sum(s["spent"] for s in slots)
    eco2, nonces, refund = {}, {}, {}
    if settled:
        work = int(settled["total_payout"]) - int(settled["fees"])
        eco2.update(chain_work=work, settlement={k: settled[k] for k in ("height", "time", "txhash")})
    if wait:
        for check in (eco2, nonces, refund):
            check.update(wait)
    else:
        eco2.update(gateway_work=spent, difference=spent - work, status="PASS" if spent == work else "FAIL")
        costs = {int(k): int(v) for k, v in settled.get("host_costs", {}).items()}
        for slot in slots:
            if slot["slot"] in costs:
                slot["chain_cost"] = costs[slot["slot"]]
                slot["chain_difference"] = slot["spent"] - costs[slot["slot"]]
        if settled.get("nonce") is None:
            nonces.update(status="INCONCLUSIVE", note="the settlement was saved without its nonce; run fetch again")
        else:
            gw, on_chain = meta["latest_nonce"], int(settled["nonce"])
            nonces.update(gateway_nonce=gw, chain_nonce=on_chain, difference=gw - on_chain,
                          status="PASS" if gw == on_chain else "FAIL")
        if not created or None in (created.get("amount"), created.get("create_devshard_fee"),
                                   settled.get("remainder")):
            refund.update(status="INCONCLUSIVE",
                          note="the amount, creation fee or remainder was not saved; run fetch again")
        else:
            charged = meta["latest_nonce"] - meta["finalize_nonces"]
            fees = int(created["create_devshard_fee"]) + meta["fee_per_nonce"] * charged
            gw, on_chain = int(created["amount"]) - spent - fees, int(settled["remainder"])
            refund.update(gateway_refund=gw, chain_refund=on_chain, difference=gw - on_chain,
                          gateway_fees=fees, fee_difference=fees - int(settled["fees"]),
                          status="PASS" if gw == on_chain else "FAIL")

    start = utc(created["time"]) if created else present[0].time
    end = utc(settled["time"]) if settled else last.time
    builds = builds_during(points, start, end)
    status = min((eco1["status"], eco2["status"], nonces["status"], refund["status"]), key=ORDER.index)
    return {"gateway": host, "escrow": escrow, "model": meta["model"], "epoch": meta["epoch"],
            "build": build_label(builds), "builds": [b or UNKNOWN for b in builds],
            "status": status, "balance": eco1, "chain": eco2, "nonces": nonces, "refund": refund, "slots": slots}


def chain_only(host, escrow, row, points):
    """An escrow its gateway created on chain that no dump of that gateway holds."""
    created = row["created"][0]
    settled = row["settled"][0] if len(row["settled"]) == 1 else None
    start = utc(created["time"])
    builds = builds_during(points, start, utc(settled["time"]) if settled else start)
    none = {"status": "INCONCLUSIVE", "note": "no gateway accounting"}
    eco2 = dict(none)
    if settled:
        eco2["chain_work"] = int(settled["total_payout"]) - int(settled["fees"])
    return {"gateway": host, "escrow": escrow, "model": created.get("model_id"), "epoch": int(created["epoch"]),
            "build": build_label(builds), "builds": [b or UNKNOWN for b in builds], "status": "INCONCLUSIVE",
            "only_on_chain": True, "balance": {"status": "INCONCLUSIVE", "note": "in no dump of the gateway"},
            "chain": eco2, "nonces": dict(none), "refund": dict(none), "slots": []}


def changes(host, dumps, selected):
    """Per slot, how the ledger balance moved between two consecutive dumps, and the nonce that moved it."""
    rows = []
    for prev, cur in zip(dumps, dumps[1:]):
        for escrow, slots in cur.money.items():
            if escrow not in selected:
                continue
            n_slots = cur.escrows.get(escrow, {}).get("slots") or prev.escrows.get(escrow, {}).get("slots") or 0
            left = {n: c for n, c in prev.costs.get(escrow, {}).items() if n not in cur.costs.get(escrow, {})}
            for slot, (r, a, f) in sorted(slots.items()):
                o = prev.money.get(escrow, {}).get(slot, (0, 0, 0))
                dr, da, df = r - o[0], a - o[1], f - o[2]
                if da + df - dr == 0:
                    continue
                matches = [(n, c) for n, c in left.items()
                           if n_slots and n % n_slots == slot and c[0] == dr and c[1] == da]
                row = {"gateway": host, "from": iso(prev.time), "to": iso(cur.time), "escrow": escrow, "slot": slot,
                       "reserved": dr, "spent": da, "refunded": df, "difference": da + df - dr,
                       "escrow_then": "retired" if cur.escrows.get(escrow, {}).get("retired") else "live"}
                if len(matches) == 1:
                    n, c = matches[0]
                    row.update(nonce=n, nonce_status=STATUS_NAMES[c[2]] if c[2] < len(STATUS_NAMES) else str(c[2]))
                rows.append(row)
    return rows


def epochs_arg(text):
    lo, _, hi = text.partition("-")
    return int(lo), int(hi or lo)


def audit(run, builds_file=None, gateways=None, epochs=None):
    dumps, unreadable = read_dumps(run)
    points = read_builds(run, builds_file)
    settlements = read_settlements(run)
    escrows, moves = [], []
    in_dumps = {e for ds in dumps.values() for d in ds for e in d.escrows}
    for host in sorted(dumps):
        if gateways and host not in gateways:
            continue
        dumped = {e: meta["epoch"] for d in dumps[host] for e, meta in d.escrows.items()}
        ids = {e: n for e, n in dumped.items() if not epochs or epochs[0] <= n <= epochs[1]}
        for escrow in sorted(ids, key=lambda e: (ids[e], int(e) if e.isdigit() else e)):
            escrows.append(audit_escrow(host, escrow, dumps[host], settlements.get(escrow), points.get(host, [])))
        moves += changes(host, dumps[host], set(ids))
        creators = {c["creator"] for e in dumped for c in (settlements.get(e) or {}).get("created", [])
                    if c.get("creator") and str(c.get("epoch")) == str(dumped[e])}
        spanned = range(min(dumped.values()), max(dumped.values()) + 1) if dumped else []
        for escrow, row in sorted(settlements.items(), key=lambda kv: (len(kv[0]), kv[0])):
            c = (row.get("created") or [{}])[0]
            epoch = int(c["epoch"]) if str(c.get("epoch", "")).isdigit() else None
            if (escrow not in in_dumps and c.get("creator") in creators and epoch in spanned
                    and (not epochs or epochs[0] <= epoch <= epochs[1])):
                escrows.append(chain_only(host, escrow, row, points.get(host, [])))
    statuses = collections.Counter(e["status"] for e in escrows)
    if not escrows:
        verdict = "NO ESCROWS"
    else:
        verdict = next(s for s in ORDER if statuses[s])
    return {
        "run": os.path.basename(os.path.abspath(run)),
        "dumps": {h: {"count": len(d), "first": iso(d[0].time), "last": iso(d[-1].time)}
                  for h, d in sorted(dumps.items()) if not gateways or h in gateways},
        "unreadable": [{"file": f, "reason": r} for f, r in unreadable],
        "chain_read": len(settlements),
        "verdict": verdict,
        "escrows": escrows,
        "changes": moves,
    }


CHECKS = {"balance": "reserved = spent + refunded", "chain": "spent = work on chain",
          "nonces": "nonce count = nonce on chain", "refund": "refund = remainder on chain"}


def totals(report):
    rows = collections.OrderedDict()
    for e in report["escrows"]:
        for check in CHECKS:
            part = e[check]
            key = (e["gateway"], e["build"], e["epoch"], check)
            row = rows.setdefault(key, collections.Counter())
            row["escrows"] += 1
            row[part["status"]] += 1
            row["difference"] += part.get("difference", 0) if part["status"] == "FAIL" else 0
    return rows


def markdown(report):
    out = [f"# Economic Auditor: {report['run']}", ""]
    only = sum(1 for e in report["escrows"] if e.get("only_on_chain"))
    out.append(f"Verdict: **{report['verdict']}**. Escrows: {len(report['escrows'])}; {only} of them only on chain, "
               f"created by a gateway in the epochs of its dumps but in none of them. "
               f"Chain read for {report['chain_read']} escrows.")
    out.append("")
    for host, d in report["dumps"].items():
        out.append(f"- `{host}`: {d['count']} dumps, {d['first']} to {d['last']}")
    for u in report["unreadable"]:
        out.append(f"- skipped `{u['file']}`: {u['reason']}")
    out += ["", "## Totals", "",
            "| Gateway | Build | Epoch | Check | Escrows | PASS | FAIL | PENDING | INCONCLUSIVE | FAIL difference, ngonka |",
            "|---|---|---:|---|---:|---:|---:|---:|---:|---:|"]
    for (host, build, epoch, check), c in totals(report).items():
        out.append(f"| {host} | {build} | {epoch} | {CHECKS[check]} | {c['escrows']} | {c['PASS']} | {c['FAIL']} | "
                   f"{c['PENDING']} | {c['INCONCLUSIVE']} | {money(c['difference'])} |")
    rest = [e for e in report["escrows"] if e["status"] != "PASS"]
    if rest:
        out += ["", "## Escrows not PASS", "",
                "Differences are gateway minus chain; the refund one splits into work and fees.", "",
                "| Gateway | Build | Epoch | Escrow | Model | Balance | Work | Nonce count | Refund | Status | Note |",
                "|---|---|---:|---:|---|---|---|---|---|---|---|"]
        for e in rest:
            cells = [f"{p['status']} {money(p['difference'])}" if p["status"] == "FAIL" else p["status"]
                     for p in (e["balance"], e["chain"], e["nonces"])]
            r = e["refund"]
            cells.append(f"FAIL {money(r['difference'])} (fees {money(r['fee_difference'])})"
                         if r["status"] == "FAIL" else r["status"])
            note = "; ".join(dict.fromkeys(e[k]["note"] for k in CHECKS if e[k].get("note")))
            out.append(f"| {e['gateway']} | {e['build']} | {e['epoch']} | {e['escrow']} | {e['model']} | "
                       f"{' | '.join(cells)} | {e['status']} | {note} |")
    bad = [(e, s) for e in report["escrows"] for s in e["slots"] if s["difference"] or s.get("chain_difference")]
    if bad:
        out += ["", "## Slots with a difference", "",
                "| Gateway | Escrow | Slot | Reserved | Spent | Refunded | Balance | Chain cost | Against chain | Dump | Settlement |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|"]
        for e, s in bad:
            st = e["chain"].get("settlement")
            where = f"{st['height']} `{st['txhash'][:12]}`" if st else ""
            out.append(f"| {e['gateway']} | {e['escrow']} | {s['slot']} | {s['reserved']:,} | {s['spent']:,} | "
                       f"{s['refunded']:,} | {money(s['difference'])} | {s.get('chain_cost', '')} | "
                       f"{money(s['chain_difference']) if 'chain_difference' in s else ''} | "
                       f"{e['balance']['dump']} | {where} |")
    if report["changes"]:
        out += ["", "## Where a balance difference appeared", "",
                "Between two consecutive dumps of a gateway: the change of reserved, spent and refunded of a slot, "
                "and the nonce that left the held costs with that reserved and spent, when exactly one did.", "",
                "| Gateway | From | To | Escrow | Slot | Reserved | Spent | Refunded | Difference | Nonce | Escrow then |",
                "|---|---|---|---:|---:|---:|---:|---:|---:|---|---|"]
        for r in report["changes"]:
            nonce = f"{r['nonce']} ({r['nonce_status']})" if "nonce" in r else ""
            out.append(f"| {r['gateway']} | {r['from']} | {r['to']} | {r['escrow']} | {r['slot']} | {r['reserved']:,} | "
                       f"{r['spent']:,} | {r['refunded']:,} | {money(r['difference'])} | {nonce} | {r['escrow_then']} |")
        sums = collections.OrderedDict()
        for r in report["changes"]:
            c = sums.setdefault((r["gateway"], r["escrow_then"]), collections.Counter())
            c["n"] += 1
            c["sum"] += r["difference"]
            c["nonce"] += "nonce" in r
        out += ["", "| Gateway | Escrow then | Changes | With one nonce | Sum, ngonka |", "|---|---|---:|---:|---:|"]
        for (host, then), c in sums.items():
            out.append(f"| {host} | {then} | {c['n']} | {c['nonce']} | {money(c['sum'])} |")
    return "\n".join(out) + "\n"


def chain_get(api, query, opener):
    txs, page = [], 1
    while True:
        url = f"{api.rstrip('/')}/cosmos/tx/v1beta1/txs?" + urllib.parse.urlencode(
            {"query": query, "limit": "100", "page": str(page)})
        with opener(url, timeout=30) as resp:
            body = json.load(resp)
        got = body.get("tx_responses") or []
        txs += got
        if not got or len(txs) >= int(body.get("total") or 0):
            return txs
        page += 1


def events_of(txs, kind, **match):
    for t in txs:
        if t.get("code") != 0:
            continue
        for ev in t["events"]:
            a = {x["key"]: x["value"] for x in ev.get("attributes", [])}
            if ev["type"] == kind and all(a.get(k) == v for k, v in match.items()):
                yield t, a


def create_fee_at(api, height, opener):
    """The escrow keeps the creation fee of the params at its creation, and the chain drops it once settled."""
    req = urllib.request.Request(f"{api.rstrip('/')}/productscience/inference/inference/params",
                                 headers={"x-cosmos-block-height": str(height)})
    with opener(req, timeout=30) as resp:
        return json.load(resp)["params"]["devshard_escrow_params"]["create_devshard_fee"]


def created_of(api, escrow, opener):
    return [{"height": t["height"], "time": t["timestamp"], "txhash": t["txhash"], "epoch": a.get("epoch_index"),
             "creator": a.get("creator"), "model_id": a.get("model_id"), "amount": a.get("amount")}
            for t, a in events_of(chain_get(api, f"devshard_escrow_created.escrow_id='{escrow}'", opener),
                                  "devshard_escrow_created", escrow_id=escrow)]


def settled_of(api, escrow, opener):
    rows = []
    for t, a in events_of(chain_get(api, f"devshard_escrow_settled.escrow_id='{escrow}'", opener),
                          "devshard_escrow_settled", escrow_id=escrow):
        msg = next((m for m in t.get("tx", {}).get("body", {}).get("messages", [])
                    if m.get("escrow_id") == escrow and "host_stats" in m), {})
        rows.append({"height": t["height"], "time": t["timestamp"], "txhash": t["txhash"], "settler": a.get("settler"),
                     "total_payout": a["total_payout"], "fees": a["fees"], "remainder": a.get("remainder"),
                     "nonce": msg.get("nonce"),
                     "host_costs": {str(h["slot_id"]): h["cost"] for h in msg.get("host_stats", [])}})
    return rows


def fetch(run, api, opener=urllib.request.urlopen, now=None):
    """Save creation and settlement of the escrows in the dumps and of the others their gateways created then."""
    dumps, _ = read_dumps(run)
    saved = read_settlements(run)
    ids = {e: meta["epoch"] for ds in dumps.values() for d in ds for e, meta in d.escrows.items()}
    count = collections.Counter()
    read_at = now or iso(datetime.datetime.now(datetime.timezone.utc))

    def read(escrow, out):
        old = saved.get(escrow) or {}
        known = old.get("created") and all("create_devshard_fee" in c for c in old["created"])
        if known and old.get("settled") and all(s.get("nonce") is not None for s in old["settled"]):
            return
        try:
            created = old.get("created") or created_of(api, escrow, opener)
            settled = settled_of(api, escrow, opener)
        except (OSError, ValueError, KeyError) as err:
            print(f"escrow {escrow}: {err}", file=sys.stderr)
            count["errors"] += 1
            return
        try:
            created = [c if "create_devshard_fee" in c else dict(c, create_devshard_fee=create_fee_at(
                api, c["height"], opener)) for c in created]
        except (OSError, ValueError, KeyError) as err:
            print(f"escrow {escrow}: creation fee: {err}", file=sys.stderr)
            count["no fee"] += 1
        saved[escrow] = {"escrow_id": escrow, "read_at": read_at, "created": created, "settled": settled}
        out.write(json.dumps(saved[escrow], sort_keys=True) + "\n")
        out.flush()
        count["read"] += 1
        count["settled"] += bool(settled)

    with open(os.path.join(run, SETTLEMENTS), "a") as out:
        for escrow in sorted(ids, key=lambda e: (len(e), e)):
            read(escrow, out)
        creators = {c["creator"] for e in ids for c in (saved.get(e) or {}).get("created", [])
                    if c.get("creator") and str(c["epoch"]) == str(ids[e])}
        epochs = range(min(ids.values()), max(ids.values()) + 1) if ids else []
        for creator, epoch in sorted((c, e) for c in creators for e in epochs):
            query = f"devshard_escrow_created.creator='{creator}' AND devshard_escrow_created.epoch_index='{epoch}'"
            try:
                found = [a["escrow_id"] for _, a in events_of(chain_get(api, query, opener), "devshard_escrow_created",
                                                               creator=creator, epoch_index=str(epoch))]
            except (OSError, ValueError, KeyError) as err:
                print(f"escrows of {creator} in epoch {epoch}: {err}", file=sys.stderr)
                count["errors"] += 1
                continue
            for escrow in found:
                if escrow not in ids:
                    count["chain only"] += 1
                    read(escrow, out)
    print(f"fetch: {count['read']} escrows read, {count['settled']} settled, "
          f"{count['chain only']} only on chain, {count['no fee']} without creation fee, {count['errors']} errors")
    return 1 if count["errors"] else 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="audit the escrows of a run folder")
    c.add_argument("run")
    c.add_argument("--builds", help="TSV host, since UTC, build: for dumps without image health lines")
    c.add_argument("--gateway", action="append", help="host name as in the dump files; repeatable")
    c.add_argument("--epochs", type=epochs_arg, help="creation epoch or range of the escrows, e.g. 534 or 534-536")
    c.add_argument("--json", help="write the full report here")
    f = sub.add_parser("fetch", help="save escrow creations and settlements from the chain into the run folder")
    f.add_argument("run")
    f.add_argument("--api", default=os.environ.get("CHAIN_API"), required="CHAIN_API" not in os.environ,
                   help="chain REST API, e.g. https://node0.gonka-dev.net/chain-api (env CHAIN_API)")
    args = p.parse_args(argv)
    if args.cmd == "fetch":
        return fetch(args.run, args.api)
    report = audit(args.run, args.builds, args.gateway, args.epochs)
    if args.json:
        with open(args.json, "w") as fh:
            json.dump(report, fh, indent=1)
    sys.stdout.write(markdown(report))
    return {"PASS": 0, "FAIL": 1}.get(report["verdict"], 2)


if __name__ == "__main__":
    sys.exit(main())
