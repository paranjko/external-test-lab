# Throughput baseline

Maximum throughput of each DevNet model through the gateway, measured in fixed rate steps, so a later release can be measured the same way and compared.

| File | What |
|---|---|
| `load.py` | Open-loop load in rate steps through an OpenAI-compatible gateway. Every request is a dataset row with a unique tag, so no answer comes from a cache. With `--base` given twice, every request goes to both gateways at the same moment with the same body. Per request and gateway: send time (UTC, ms), response id, empty answer flag, error text, time to first token (reasoning included), to the first answer token, full time, status, error class, tokens, finish reason |
| `summary.py` | Table per gateway and step: completed requests and output tokens per second, time to first token and full time (p50, p95, p99), time to the first answer token (p50, p95), errors by type |
| `vllm-sample.sh` | Read only: running and waiting requests, KV cache use and token counters of vLLM on each ML host, every 5 s |
| `devshard-sample.sh` | Read only: the metrics of each `devshardd` process on each devshard host, every 15 s, so each DevShard version is measured on its own; the public `/devshard/metrics` of a host shows only the newest version |
| `devshard-summary.py` | Table per window and version: inference time on the host (mean, p50, p95, p99; past the top bucket of 10 s only the share), outcomes, validations, memory, CPU and restarts |

Host CPU, memory and GPU during a run: `../devshard-v6-load/remote-node-sampler.sh`.

## Run

```bash
python3 load.py --base https://<gateway>/gateway/v6 --key-file <client key file> --model Qwen/Qwen3-8B \
  --dataset <rows.jsonl> --stages 4:4m,8:4m,12:4m,16:4m,20:4m,24:4m --max-tokens 256 --out <run dir>
python3 summary.py <run dir>
devshard-sample.sh <out dir> <seconds> gdc-node0 gdc-node2 ...
python3 devshard-summary.py <out dir> NAME=<start>/<end> ... [--per-host]
```

Mirror two gateways, one key file per gateway:

```bash
python3 load.py --base https://<gateway A>/gateway/v6 --base https://<gateway B>/gateway/v6 \
  --key-file <key A> --key-file <key B> --model Qwen/Qwen3-8B --dataset <rows.jsonl> --stages 3:24h --max-tokens 256 --out <run dir>
```

Records go to `requests-<UTC hour>.jsonl`, one file per hour, appended and never rewritten. `run.json` keeps the stages, `max_tokens`, seed and dataset sha256: the same arguments repeat the same requests. A request carries only the model, messages, streaming and `max_tokens`; sampling parameters of a row are not sent, so every run uses the model's defaults.
