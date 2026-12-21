# Devshard gateway v6.1.1

Image:
```text
ghcr.io/gonka-ai/devshard-gateway:mainnet-v0.2.16-v6.1.1
```

Pinned digest:
```text
ghcr.io/gonka-ai/devshard-gateway@sha256:bc8bc0a6f39b101733b19c1f8418ff6ce796b29069b90b5ab7b7351a2d035184
```
Session protocol: `v6.1`. Route: `/devshard/v6.1`.

## From v6.0.x

**Do not swap the image on a v6 store.** An escrow stays on the protocol
version it was created under. Run v6.1.1 as a second gateway with a new volume
and new escrows, move the front to it, and keep the v6 gateway until its
escrows are settled. A first install follows sections 1–4 and enables rotation
as in section 5.

### 1. Prepare

- Check the chain registry for `v6.1`:
```bash
curl -fsS https://rpc.gonka.gg/chain-api/productscience/inference/inference/devshard_approved_versions
```
- Save the Compose file and the full admin settings of the v6 gateway.
- Check free disk and RAM for a second gateway and choose two unused loopback
  ports: API and accounting.
- Fund the wallet for a second pool. The v6 escrows keep their deposits until
  the v6 gateway settles them at the end of the next epoch. When rotation
  starts, each model buys `target_count` + `reserve_count` escrows, and
  `temp_count` more before every epoch switch. With the values in section 3
  that is 13 × 2.5 GNK per model. A create the wallet cannot pay for is
  refused.
- Adapt a front that takes per-model limits from the gateway: admission counts
  tokens in flight, not requests. Per-model limit in requests =
  `devshard_gateway_enforced_max_output_tokens_by_model` ÷ the model's
  `max_tokens_cap`; `devshard_gateway_enforced_max_concurrent_requests_by_model`
  no longer follows weight. Per-model in-flight =
  `devshard_gateway_inflight_requests_by_model`. Do not sum
  `devshards[].active_requests`: it also counts requests that wait for timeout
  votes.

### 2. Start the new gateway

Set `GATEWAY_V61_PORT`, `GATEWAY_V61_STATS_PORT`, `GATEWAY_V61_GOMEMLIMIT`,
`GATEWAY_V61_ROTATION_MODELS_JSON` (section 3) and the required keys in your
deployment environment. Add `docker-compose.v61.yml`. From v6.0.x this is your
v6 service under a new name, with the new image, a new volume and new ports:

```yaml
services:
  gateway-v61:
    image: ghcr.io/gonka-ai/devshard-gateway@sha256:bc8bc0a6f39b101733b19c1f8418ff6ce796b29069b90b5ab7b7351a2d035184
    restart: unless-stopped
    stop_grace_period: 30s
    environment:
      GOMEMLIMIT: ${GATEWAY_V61_GOMEMLIMIT:?required}
      DEVSHARD_PORT: "8080"
      DEVSHARD_ADMIN_API_KEY: ${DEVSHARD_ADMIN_API_KEY:?required}
      DEVSHARD_PRIVATE_KEY: ${DEVSHARD_PRIVATE_KEY:?required}
      DEVSHARDS_JSON: ""
      DEVSHARD_CHAIN_ID: gonka-mainnet
      DEVSHARD_CHAIN_RPC: https://rpc.gonka.gg/chain-rpc
      DEVSHARD_CHAIN_GRPC: rpc.gonka.gg:9090
      CHAIN_GRPC_TLS: "true"
      DEVSHARD_PUBLIC_API: https://rpc.gonka.gg
      DEVSHARD_PARAMS_SOURCE: chain
      DEVSHARD_STORAGE_DIR: /root/.devshard-gateway
      DEVSHARD_SESSION_RETENTION_EPOCHS: "2"
      DEVSHARD_TX_GAS_LIMIT: "700000"
      DEVSHARD_LOG_FORMAT: json
      DEVSHARD_POC_REQUEST_MODE: relaxed
      DEVSHARD_STATS_ENABLED: "true"
      DEVSHARD_STATS_PORT: "9091"
      DEVSHARD_STATS_RETENTION_EPOCHS: "2"
      DEVSHARD_ESCROW_ROTATION_ENABLED: "false"
      DEVSHARD_ESCROW_ROTATION_SETTLEMENT_ENABLED: "false"
      DEVSHARD_ESCROW_ROTATION_PREVIOUS_EPOCH_SETTLEMENT_ENABLED: "true"
      DEVSHARD_ESCROW_ROTATION_PRE_POC_BLOCKS: "300"
      DEVSHARD_ESCROW_ROTATION_MODELS_JSON: ${GATEWAY_V61_ROTATION_MODELS_JSON:?required}
      GATEWAY_MAX_CONCURRENT_REQUESTS: "2048"
      GATEWAY_DEFAULT_MAX_TOKENS: "4096"
      GATEWAY_MAX_TOKENS_CAP: "4096"
    volumes:
      - gateway_v61_data:/root/.devshard-gateway
    ports:
      - "127.0.0.1:${GATEWAY_V61_PORT:?required}:8080"
      - "127.0.0.1:${GATEWAY_V61_STATS_PORT:?required}:9091"
    healthcheck:
      test: ["CMD", "wget", "-q", "--spider", "http://localhost:8080/healthz"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 10s

volumes:
  gateway_v61_data:
```

Every variable the file does not set keeps the gateway default.

- `GOMEMLIMIT`: the default template ships 3400MiB. A loaded gateway needs
  more: size it to your load and to the RAM you can give.
- `DEVSHARD_STATS_ENABLED: "true"` turns on the accounting API on port 9091.
  It is off by default. Keep it on.
- `GATEWAY_MAX_TOKENS_CAP`: raise it only if your clients need longer answers.
  A higher cap admits fewer requests at once.

Include any additional overlays required by your deployment in every command.
Start only the new service; leave the front on the v6 gateway.
```bash
docker compose -f docker-compose.yml -f docker-compose.v61.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.v61.yml pull gateway-v61
docker compose -f docker-compose.yml -f docker-compose.v61.yml \
  up -d --no-deps --no-build gateway-v61

A="http://127.0.0.1:${GATEWAY_V61_PORT:?required}"
H="Authorization: Bearer ${DEVSHARD_ADMIN_API_KEY:?required}"
curl -fsS "$A/v1/status"
```
The log must show `gateway started` with `version v6.1`. A `healthy` container
means the process answers, not that it serves chat.

### 3. Configure

The new store is empty. From v6.0.x, repeat what the v6 gateway holds: the
client key, the `models` blocks (`access`, `participants`, `max_tokens_cap`),
model filters and `rotation_models_json`. Write settings with `POST`: `PUT`
replaces the whole document and drops what it omits.

#### Required settings

**Open the models to clients.** Create the client key first, then set
`access` for every offered model. In the other order the settings write answers
400: an `api_key` model needs an active key. Until both are done, client keys
get 401.
```bash
curl -fsS -X POST "$A/v1/admin/api-keys" -H "$H" -H 'Content-Type: application/json' \
  -d '{"label":"front","key":"<FRONT_KEY>"}'
curl -fsS -X POST "$A/v1/admin/settings" -H "$H" -H 'Content-Type: application/json' \
  -d '{"models":{"<MODEL_ID>":{"access":"api_key"}}}'
```
`<FRONT_KEY>` is the key your front already sends: at least 16 characters, not
the admin key. Keys live in `gateway.db` in plain text: the volume and its
backups are secret.

**Use the gateway defaults for the token budgets per 10,000 weight. Do not
set the variables and do not add overrides.** Check that `capacity[]` in
`/v1/status` reads `input_tokens_per_10000_weight: 500000` and
`output_tokens_per_10000_weight: 131072`.

**Automatic settlement inside the current epoch must be disabled. Settlement
of the previous epoch must be enabled:**

- `DEVSHARD_ESCROW_ROTATION_SETTLEMENT_ENABLED: "false"` — a retired escrow is
  parked and is not settled in its own epoch.
- `DEVSHARD_ESCROW_ROTATION_PREVIOUS_EPOCH_SETTLEMENT_ENABLED: "true"` — the
  gateway settles parked escrows once their epoch is over.
- No `settlement_enabled` or `previous_epoch_settlement_enabled` in any
  `rotation_models_json` entry, and no `rotation_settlement_enabled` or
  `rotation_previous_epoch_settlement_enabled` in the admin settings.

**The accounting API must be enabled:** `DEVSHARD_STATS_ENABLED: "true"`.

**Every escrow is 2.5 GNK and every model keeps 4 temp escrows:**
`"amount": 2500000000` and `"temp_count": 4` in every `rotation_models_json`
entry.

#### Rotation models

`GATEWAY_V61_ROTATION_MODELS_JSON` is one JSON array with an entry per offered
model. In a Compose `.env` file put the array on one line inside single quotes.
The values to run:

```json
[{"model_id": "<MODEL_ID>", "target_count": 8, "temp_count": 4, "reserve_count": 1,
  "amount": 2500000000, "private_key_env": "DEVSHARD_PRIVATE_KEY", "max_unsettled": 512}]
```

| Field | Value | Why |
| --- | --- | --- |
| `target_count` | 8 | Regular escrows the model keeps. Size it to your load. |
| `temp_count` | 4 | Temp escrows bought 300 blocks before the epoch switch. Use 4. **Never 0**: nothing then bridges the switch and all models answer 503 `no escrow capacity`. |
| `reserve_count` | 1 | A full standby escrow, taken only when no regular one can pay for a request. Once taken, the planner buys another. |
| `amount` | 2500000000 | 2.5 GNK, the deposit in ngonka. Use this value. |
| `private_key_env` | `DEVSHARD_PRIVATE_KEY` | Required in every entry. Without it no create can be signed. |
| `max_unsettled` | 512 | Parked escrows count against it until they are settled, which happens only after the epoch ends. With the default the planner stops creating under load and models answer 503 `no escrow capacity`. |

Later changes go through `POST /v1/admin/settings` with `rotation_models_json`
(the same array as a string). They apply without a restart and survive it.
Mirror them into the environment. Always send the full array with
`private_key_env` in every entry.

### 4. Create and check new escrows

Rotation is still off. Create one 2.5 GNK escrow per offered model. Set
`MODEL` to the exact model ID:
```bash
curl -fsS -X POST "$A/v1/admin/escrows" -H "$H" \
  -H 'Content-Type: application/json' \
  -d "{\"model_id\":\"${MODEL:?required}\",\"amount\":2500000000,\"private_key_env\":\"DEVSHARD_PRIVATE_KEY\",\"activate\":true}"
```
402 means the wallet cannot pay the amount plus the fee; nothing was broadcast.

Using the client key, check each offered model straight on the new gateway:

- Non-stream response with valid content.
- SSE with content, finish reason and stream termination.
- Structured tool call.

Change the prompt between attempts: the gateway caches responses for an hour.

Check `session_version: v6.1` and `phase: active` in `/v1/status`, and
`route_prefix: /devshard/v6.1` on the row in `GET /v1/admin/devshards`. Check
that `GET /api/v1/epochs` answers on the accounting port. Resolve failures
before moving traffic.

### 5. Switch traffic

Pick the moment: Inference phase, no confirmation PoC running, more than 1500
blocks before the epoch switch, wallet funded.

1. Enable rotation on the new gateway and wait for the pool.
```bash
curl -fsS -X POST "$A/v1/admin/settings" -H "$H" -H 'Content-Type: application/json' \
  -d '{"rotation_enabled":true}'
curl -fsS "$A/v1/admin/devshards" -H "$H"
```
2. Update inference and accounting together. For a front using these variables
   on the same Docker network:
```text
GATEWAY_URL=http://gateway-v61:8080/v1
GONKA_ACCOUNTING_URL=http://gateway-v61:9091
```
   Recreate only the front service. A restart may interrupt open SSE
   connections.
3. Disable rotation on the v6 gateway at once: post
   `{"rotation_enabled":false}` to it. Both gateways spend the same wallet
   while both rotate. Do not stop it.
4. Verify client requests and accounting through the front.
5. Update monitoring targets, exporter volume mounts and operator tools to the
   new gateway.

### 6. Retire the v6 gateway

- Keep it running with rotation off and settlement of the previous epoch on.
  It parks its escrows before their settlement deadline and settles them
  itself.
- **An escrow the chain prunes unsettled returns nothing.** Near the end of
  the next epoch check `GET /v1/admin/devshards` on the v6 gateway. Settle a
  row that is still parked by hand:
  `POST /v1/admin/devshards/<ESCROW_ID>/settle`.
- Remove the service and its volume once it holds no escrow that is active or
  waits for settlement.

### Rollback

1. Check that the v6 gateway still holds escrows of the current epoch. After
   an epoch switch with its rotation off it holds none.
2. Restore the old inference and accounting upstreams; recreate only the front.
3. Enable rotation on the v6 gateway. Post `{"rotation_enabled":false}` to the
   new gateway.
4. Restore monitoring and operator targets.
5. Keep the new gateway and its volume until its escrows are settled.

## From v6.1.0

The store, environment and settings stay. Only the image changes.

1. Pick the moment: no confirmation PoC running
   (`is_confirmation_poc_active` is `false` in
   `https://rpc.gonka.gg/v1/epochs/latest`) and the escrows of the previous
   epoch already settled. On restart the gateway reattaches every escrow.
2. Save the Compose file, the admin settings and the logs of the running
   container. Recreating the container deletes its logs.
3. Put the pinned digest into the service and recreate only it.
4. Check: `docker inspect --format '{{.Config.Image}}' <container>` shows the
   pinned digest, `GET /v1/admin/devshards` and the admin settings are as
   before, and chat works through the front on every offered model.

## Host lists

`participants` in the admin settings keeps hosts out of client traffic. It
holds lists of host addresses for all models, or for one model under
`models.<MODEL_ID>.participants`. A list a model names replaces the network
list for that model.

- **`trust`.** When it is not empty, only its hosts get client traffic and the
  nonces of the others are burned. An empty `trust` routes to every host.
  Check the list after every epoch switch: a new host that is not in it gets
  no traffic.
- **`shadow`.** Its hosts get probes instead of client traffic. A probe
  repeats a queued client request and is paid from your escrows; the probe
  rate follows the host's share of slots. **Keep at most 2–3 hosts in
  `shadow`, and never a host with a large share of a model's weight.** Exclude
  the others through `trust`. With seven hosts that held most of one model's
  slots in `shadow`, probes rose from about 900 to 18,000 per 10 minutes, the
  process reached its memory limit and the other models stopped serving
  normally.
- **A narrow `trust` needs more escrows.** It leaves each escrow few usable
  slots, and the planner sizes the pool by money, not by trusted slots. Raise
  `target_count` for that model.

Write the lists with `POST /v1/admin/settings` only. A `PUT` without
`participants` clears them, and a cleared `trust` routes to every host again.
Do not send `"models": {"<MODEL_ID>": null}`: it drops the model's whole
block.
```bash
curl -fsS -X POST "$A/v1/admin/settings" -H "$H" -H 'Content-Type: application/json' \
  -d '{"models":{"<MODEL_ID>":{"participants":{"trust":["gonka1...","gonka1..."],"shadow":[]}}}}'
```
`GET /v1/admin/state` shows the lists every model runs under.
