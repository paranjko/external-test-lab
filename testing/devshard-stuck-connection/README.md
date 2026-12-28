# DevShard stuck connection test

`peerconn_stuck_conn_test.go` checks that DevShard opens a new connection to a host when the old one only refuses `Attach`. It runs inside the `gonka-ai/gonka` tree and needs no stand.

Run from the root of this repository:

```bash
git clone --depth 1 --branch devshard/v7 https://github.com/gonka-ai/gonka.git
cp testing/devshard-stuck-connection/peerconn_stuck_conn_test.go gonka/devshard/transport/
docker run --rm -v "$PWD/gonka":/src -w /src/devshard -e CGO_ENABLED=0 golang:1.25.9 \
  go test -tags devshard_test ./transport/ -run '^TestPeerConn_AttachLeavesAStuckConnection$' -count=1 -v
```

The same with a real Caddy in front of the host, which times out on a stalled request body:

```bash
cd testing/devshard-stuck-connection
CADDY_IMAGE=caddy:2.11.7-alpine docker compose run --rm --use-aliases test
docker compose down
```

A case passes when the session is up within 17 s, three waits at the longest pause between attempts. Behind Caddy it must also come up on a new connection; otherwise Caddy did not time out and the run proves nothing.

| DevShard | Proxy | Result on 2026-12-28 |
|---|---|---|
| `devshard/v7` at `002820250` | stub, keeps the refused connection open | FAIL: one connection, 10 or 11 refusals |
| `devshard/v7` at `002820250` | stub, closes the refused connection | PASS |
| `v6.1.0-rc3` at `2b4df9356` | stub, keeps the refused connection open | FAIL: one connection, 11 refusals |
| `v6.1.0-rc3` at `2b4df9356` | stub, closes the refused connection | PASS |
| `devshard/v7` at `002820250` | Caddy 2.11.7 | FAIL: one connection, `499` on every attempt after the stall |
| `devshard/v7` at `002820250` | Caddy 2.11.9 | PASS |

With `p.http.CloseIdleConnections()` after a failed `Attach` in `devshard/transport/peerconn.go`, all cases pass on `devshard/v7`. This shows the cause, it is not a reviewed fix.
