#!/usr/bin/env python3
"""Per-step table of a load.py run: throughput, time to first token, full response time, tokens and errors.

summary.py RUN_DIR [--json]
"""
import collections, json, os, sys


def pct(values, p):
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p / 100 * (len(values) - 1))))]


run_dir = sys.argv[1]
run = json.load(open(os.path.join(run_dir, "run.json")))
recs = [json.loads(l) for l in open(os.path.join(run_dir, "requests.jsonl")) if l.strip()]
by_stage = collections.defaultdict(list)
for r in recs:
    by_stage[r["stage"]].append(r)
rows = []
for i, (rps, dur) in enumerate(run["stages"]):
    rs = by_stage.get(i, [])
    ok = [r for r in rs if r.get("status") == 200 and "error" not in r]
    errors = collections.Counter(r["error"] for r in rs if "error" in r)
    toks = sum(r.get("completion_tokens") or 0 for r in ok)
    ttft = [r["first_token_s"] for r in ok if "first_token_s" in r]
    answer = [r["first_content_s"] for r in ok if "first_content_s" in r]
    total = [r["total_s"] for r in ok]
    finish = collections.Counter(r.get("finish", "none") for r in ok)
    rows.append({
        "stage": i, "target_rps": rps, "duration_s": dur, "offered": len(rs), "ok": len(ok),
        "ok_rps": round(len(ok) / dur, 2), "out_tokens_per_s": round(toks / dur, 1),
        "mean_out_tokens": round(toks / len(ok), 1) if ok else None,
        "ttft_p50": pct(ttft, 50), "ttft_p95": pct(ttft, 95), "ttft_p99": pct(ttft, 99),
        "answer_p50": pct(answer, 50), "answer_p95": pct(answer, 95),
        "total_p50": pct(total, 50), "total_p95": pct(total, 95), "total_p99": pct(total, 99),
        "errors": dict(errors), "finish": dict(finish),
    })
if "--json" in sys.argv:
    print(json.dumps({"run": run, "stages": rows}, indent=2))
    sys.exit()


def f(v):
    return "-" if v is None else f"{v:.2f}"


print(f"{run['model']} via {run['base']}, run {run['run_id']}, dataset sha256 {run['dataset_sha256'][:12]}, "
      f"max_tokens {run['max_tokens'] or 'per row'}")
print(f"{'rps':>5} {'sent':>6} {'ok':>6} {'ok/s':>6} {'tok/s':>7} {'tok/req':>7} "
      f"{'ttft50':>7} {'ttft95':>7} {'ttft99':>7} {'ans50':>7} {'ans95':>7} {'tot50':>7} {'tot95':>7} {'tot99':>7}  errors / finish")
for r in rows:
    print(f"{r['target_rps']:>5g} {r['offered']:>6} {r['ok']:>6} {r['ok_rps']:>6} {r['out_tokens_per_s']:>7} "
          f"{(r['mean_out_tokens'] or 0):>7} {f(r['ttft_p50']):>7} {f(r['ttft_p95']):>7} {f(r['ttft_p99']):>7} "
          f"{f(r['answer_p50']):>7} {f(r['answer_p95']):>7} "
          f"{f(r['total_p50']):>7} {f(r['total_p95']):>7} {f(r['total_p99']):>7}  {r['errors'] or '-'} / {r['finish']}")
