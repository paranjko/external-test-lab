# Gateway regression pack

Smoke (step 2) and regression (step 4) checks of the [gateway methodology](../methodology/gateway.md), sent to a deployed gateway as a client over HTTPS. Python 3.10+, standard library only, no SSH.

| Group | Checks | Expected |
|---|---|---|
| `smoke` | one request per model, with and without streaming | `200` with content and a finish reason; the stream ends with `[DONE]` |
| `keys` | a wrong key; no key | `401`; `401` or `403` |
| `bad-client` | 23 malformed bodies, then a normal request; 8 connections at once with one key | a `4xx` for each body, never `5xx`; then `200`; every connection `200` or `429` |
| `admin` | admin routes with no key, a wrong key and the client key; `..`, `//` and case tricks on their paths; with the admin key: `/v1/admin/state`, `/metrics`, an unknown escrow | closed (`401`, `403` or `404`, no admin body); `200`, `200` with `devshard_` metrics, `404` |
| `body-stall` | one request whose body stalls for 40 s, then 3 requests on that connection and 20 on new ones | only the stalled request is refused; with the admin key, `devshard_http_requests_total{status="400"}` grows |
| `cache` | the same request twice, with and without streaming | the repeat returns the first answer's id; with the admin key, `devshard_gateway_cache_hits_total` grows by 2 |
| `stream-drop` | the client closes a stream after the first content | the next request gets `200` |

A check the client cannot see, such as a log line, is not part of the pack.

## Run

```bash
export GATEWAY_URL=https://<gateway> GATEWAY_CLIENT_KEY=<client key>
export GATEWAY_ADMIN_KEY=<admin key>          # optional
python3 testing/gateway-regression/gateway_regression.py --report report.json
```

`GATEWAY_ADMIN_URL` sets where admin routes answer if not at `GATEWAY_URL`; `GATEWAY_MODELS` limits the models (comma-separated, default `/v1/models`). `--group` runs one group; `--help` lists the counts. Exit `0` with no `FAIL`, `1` otherwise. Without `GATEWAY_URL` or `GATEWAY_CLIENT_KEY` every check is `SKIP`. Keys are read only from the environment, are sent only over `https://` (`http://` only to `127.0.0.1`) and are replaced by `***` in every field of the output and the report.

The `gateway-regression` workflow runs the pack on demand and daily with the repository secrets `GATEWAY_REGRESSION_URL`, `GATEWAY_REGRESSION_CLIENT_KEY`, optional `GATEWAY_REGRESSION_ADMIN_KEY` and `GATEWAY_REGRESSION_ADMIN_URL`, and the variable `GATEWAY_REGRESSION_MODELS`.

## Self-test

```bash
python3 -m unittest discover -s testing/gateway-regression -p 'test_*.py'
```

`stub_gateway.py` answers on 127.0.0.1 as the gateway does. Each check passes against it and fails against a stub with the matching fault: a wrong key accepted, a `500` for broken JSON, no cache, a stall that breaks later requests or is not refused, open admin routes, a path bypass, a drop that breaks later requests.
