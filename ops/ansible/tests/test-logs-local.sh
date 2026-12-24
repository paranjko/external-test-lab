#!/usr/bin/env bash
# Run the log store and the agent from the role files in local Docker and check the pipeline end to end:
# push needs the password, labels are host/container/service, excluded containers stay out,
# every line arrives once, secrets are masked and ordinary lines are not.
set -Eeuo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
images() { grep -E "^$1:" "$here/inventory/group_vars/all/versions.yml" | awk '{print $2}'; }
loki_image="$(images loki_image)"; alloy_image="$(images alloy_image)"; caddy_image="$(images caddy_image)"
work="$(mktemp -d)"; net=logs-test-grafana; port=13101; tag="logs-test-$$"
cleanup() {
  docker rm -f "$tag-secrets" "$tag-excluded" >/dev/null 2>&1 || true
  docker compose -p "$tag-agent" --project-directory "$work/agent" -f "$work/agent/compose.yaml" -f "$work/agent/test.yaml" down -v >/dev/null 2>&1 || true
  docker compose -p "$tag-store" --project-directory "$work/store" down -v >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT
fail() { echo "FAIL $*" >&2; exit 1; }
pass() { echo "PASS $*"; }

docker network create "$net" >/dev/null
cp -R "$here/roles/logs_store/files" "$work/store"
cp -R "$here/roles/logs_agent/files" "$work/agent"
password="$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
hash="$(printf '%s\n' "$password" | docker run --rm -i "$caddy_image" caddy hash-password)"
printf "LOGS_PUSH_HASH='%s'\n" "$hash" >"$work/store/caddy.env"
cat >"$work/store/.env" <<ENV
LOKI_IMAGE=$loki_image
CADDY_IMAGE=$caddy_image
LOGS_PUSH_HOST=logs.test
LOGS_PUSH_USER=stand
LOGS_PUSH_PORT=$port
LOGS_GRAFANA_NETWORK=$net
LOKI_CONFIG=test
CADDY_CONFIG=test
ENV
docker compose -p "$tag-store" --project-directory "$work/store" up -d --quiet-pull >/dev/null
for _ in $(seq 60); do curl -fsS 127.0.0.1:3100/ready 2>/dev/null | grep -qx ready && break; sleep 2; done
curl -fsS 127.0.0.1:3100/ready | grep -qx ready || fail "Loki is not ready"
pass "Loki ready"
for _ in $(seq 30); do
  docker compose -p "$tag-store" --project-directory "$work/store" exec -T push cat /data/caddy/pki/authorities/local/root.crt >"$work/agent/alloy/push-ca.crt" 2>/dev/null && break
  sleep 1
done
grep -q 'BEGIN CERTIFICATE' "$work/agent/alloy/push-ca.crt" || fail "no CA from the push endpoint"

push() { curl -sS -o /dev/null -w '%{http_code}' --cacert "$work/agent/alloy/push-ca.crt" --resolve "logs.test:$port:127.0.0.1" "$@"; }
body='{"streams":[{"stream":{"host":"probe"},"values":[["'"$(date +%s)000000000"'","probe"]]}]}'
[[ "$(push -X POST -H 'Content-Type: application/json' --data "$body" "https://logs.test:$port/loki/api/v1/push")" == 401 ]] || fail "push without the password is not refused"
[[ "$(push -u "stand:wrong" -X POST -H 'Content-Type: application/json' --data "$body" "https://logs.test:$port/loki/api/v1/push")" == 401 ]] || fail "push with a wrong password is not refused"
[[ "$(push -u "stand:$password" -G "https://logs.test:$port/loki/api/v1/query" --data-urlencode 'query={host="probe"}')" == 404 ]] || fail "the push port answers a query"
[[ "$(push -u "stand:$password" -X POST -H 'Content-Type: application/json' --data "$body" "https://logs.test:$port/loki/api/v1/push")" == 204 ]] || fail "push with the password is refused"
pass "push port: 401 without or with a wrong password, 404 for reads, 204 with the password"

cat >"$work/agent/.env" <<ENV
ALLOY_IMAGE=$alloy_image
ALLOY_CONFIG=test
ENV
cat >"$work/agent/alloy.env" <<ENV
LOGS_HOST=gdc-test
LOGS_PUSH_URL=https://logs.test:$port/loki/api/v1/push
LOGS_PUSH_USER=stand
LOGS_PUSH_PASSWORD=$password
ENV
# Docker Desktop has no host journal or machine id to mount.
cat >"$work/agent/test.yaml" <<'YAML'
services:
  alloy:
    extra_hosts: ["logs.test:host-gateway"]
    volumes: !override
      - ./alloy:/etc/alloy:ro
      - /var/run/docker.sock:/var/run/docker.sock:ro
      - alloy-data:/var/lib/alloy/data
YAML

# Each secret below must not reach the store; each kept line must arrive as written.
secrets=(
  "abandon ability able about above absent absorb abstract absurd abuse access accident"
  "test-bearer-not-a-real-token"
  "sk-test-0123456789abcdef"
  "0x0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
  "TUlJRXZRSUJBREFOQmdrcWhraUc5dzBCQVFFRkFBU0NCS2N3Z2dTakFnRUFBb0lCQVFDNw=="
  "dGVzdHByaXZ2YWx1ZXRlc3Rwcml2dmFsdWV0ZXN0cHJpdg=="
  "c2VjcmV0LW11c3Qtbm90LWxlYWs="
)
kept=(
  "api_key_id=17 escrow 42 served"
  "tx 5F2B1C3D4E5F60718293A4B5C6D7E8F9001122334455667788990AABBCCDDEEFF committed"
  "failed to dial peer: context deadline exceeded after 3 tries"
)
script='
echo "mnemonic: abandon ability able about above absent absorb abstract absurd abuse access accident"
echo "GET /v1 authorization: Bearer test-bearer-not-a-real-token"
echo "request api_key=sk-test-0123456789abcdef model=qwen"
echo "{\"private_key\":\"0x0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\"}"
echo "-----BEGIN PRIVATE KEY-----TUlJRXZRSUJBREFOQmdrcWhraUc5dzBCQVFFRkFBU0NCS2N3Z2dTakFnRUFBb0lCQVFDNw=="
echo "{\"priv_key\":{\"type\":\"tendermint/PrivKeyEd25519\",\"value\":\"dGVzdHByaXZ2YWx1ZXRlc3Rwcml2dmFsdWV0ZXN0cHJpdg==\"}}"
echo "headers {\"Authorization\":[\"Basic c2VjcmV0LW11c3Qtbm90LWxlYWs=\"]}"
echo "api_key_id=17 escrow 42 served"
echo "tx 5F2B1C3D4E5F60718293A4B5C6D7E8F9001122334455667788990AABBCCDDEEFF committed"
echo "failed to dial peer: context deadline exceeded after 3 tries"
printf "long-line "; head -c 300000 /dev/zero | tr "\\0" x; echo
echo "end-of-test-lines"
sleep 600'
docker run -d --name "$tag-secrets" -p 127.0.0.1::8080 -p 127.0.0.1::8081 alpine:3.22 sh -c "$script" >/dev/null
docker run -d --name "$tag-excluded" --label com.docker.compose.service=cadvisor alpine:3.22 sh -c 'echo excluded-line; sleep 600' >/dev/null
docker compose -p "$tag-agent" --project-directory "$work/agent" -f "$work/agent/compose.yaml" -f "$work/agent/test.yaml" up -d --quiet-pull >/dev/null

query() { curl -fsSG 127.0.0.1:3100/loki/api/v1/query_range --data-urlencode "query=$1" --data-urlencode since=15m --data-urlencode limit=1000; }
for _ in $(seq 60); do query "{container=\"$tag-secrets\"}" | grep -q end-of-test-lines && break; sleep 2; done
out="$(query "{container=\"$tag-secrets\"}")"
grep -q end-of-test-lines <<<"$out" || fail "agent lines did not reach the store"
pass "agent lines reached the store"

labels="$(curl -fsSG 127.0.0.1:3100/loki/api/v1/series --data-urlencode "match[]={host=\"gdc-test\"}" --data-urlencode start="$(($(date +%s) - 900))" | jq -c '[.data[] | keys] | unique')"
[[ "$labels" == '[["container","host","service"]]' ]] || fail "series labels: $labels"
jq -e --arg c "$tag-secrets" '[.data.result[].stream] | all(.host == "gdc-test" and .container == $c and .service == $c)' <<<"$out" >/dev/null || fail "label values: $(jq -c '[.data.result[].stream]' <<<"$out")"
pass "labels host, container, service only"

lines="$(jq -r '.data.result[].values[][1]' <<<"$out")"
[[ "$(grep -c . <<<"$lines")" == 12 ]] || fail "expected 12 lines once each, got $(grep -c . <<<"$lines"): a container with two ports must be read once"
pass "every line arrives once"
for s in "${secrets[@]}"; do ! grep -qF "$s" <<<"$lines" || fail "secret reached the store: ${s:0:12}..."; done
pass "secrets masked: ${#secrets[@]}"
for k in "${kept[@]}"; do grep -qxF "$k" <<<"$lines" || fail "ordinary line changed: $k"; done
pass "ordinary lines kept: ${#kept[@]}"
long="$(awk '/^long-line /{print length($0)}' <<<"$lines")"
[[ "$long" == 262144 ]] || fail "a 300 KB line must arrive cut to 256 KB, got ${long:-nothing}"
pass "a line over 256 KB is cut, not lost"

sleep 5
[[ "$(query "{container=\"$tag-excluded\"}" | jq '.data.result | length')" == 0 ]] || fail "excluded container reached the store"
pass "excluded container stays out"
