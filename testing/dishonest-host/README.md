# Dishonest host

The dishonest host of the [defect hunting methodology](../methodology/defect-hunting.md#dishonest-host). A proxy sits between the ML proxy of a host (`nginx`, port 5000) and its ML node and spoils the execute requests of the host by scenario. The DevShard build, the node record of the API and the PoC port stay as they are. Python 3.10+, standard library only.

| Scenario | # | What the proxy does | Setting, default |
|---|---|---|---|
| `pass` | | everything goes through | |
| `slow` | H1 | first content at once, then a pause before each of the next contents | `PAUSE_S` 25, `PAUSES` 3 |
| `stall` | H2 | a silence after the first content | `STALL_S` 45 |
| `silent` | H3 | takes the request, sends nothing, does not call the model | `SILENT_MAX_S` 2400 |
| `cut` | H4 | drops the connection after some contents | `CUT_AFTER` 5 |
| `unavailable` | H5 | answers `503`, does not call the model | |
| `other-prompt` | H6 | the model answers another prompt | `OTHER_PROMPT` |

Only `POST /v1/chat/completions` is spoiled. A request with `enforced_tokens`, the host validating another host, and every other path go through unchanged. Each request is one JSON line in `docker logs dishonest-proxy`: time, scenario, applied scenario, status, events, contents, duration.

## On a host

Where: the host whose ML node turns dishonest, as root. `<dir>` is the folder of its ML proxy compose project, `<inference>` its ML proxy container, `<checkout>` a clone of this repository.

Start the proxy in `pass` on the network of the ML proxy:

```bash
docker run -d --name dishonest-proxy --network "$(docker inspect <inference> --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}')" \
  -v <checkout>/testing/dishonest-host:/app:ro -e UPSTREAM=http://mlnode-308:5000 \
  python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 python /app/proxy.py
```

Send port 5000 of the ML proxy through it. `nginx.conf` is a bind-mounted file: rewrite it in place, `sed -i` would leave the container on the old copy.

```bash
cd <dir> && cp nginx.conf nginx.conf.before-402
sed 's/server mlnode-308:5000 resolve;/server dishonest-proxy:5000 resolve;/' nginx.conf.before-402 > nginx.conf
docker exec <inference> nginx -t && docker exec <inference> nginx -s reload
```

Switch the scenario now; requests already running keep theirs:

```bash
docker exec dishonest-proxy python /app/proxy.py set slow
docker exec dishonest-proxy python /app/proxy.py show
```

Or install a schedule: each line is a time with its offset and the scenario from then on; before the first line it is `pass`. `set` cancels the schedule. Each change of the scenario in force is a `switch` line in the log.

```bash
docker exec -i dishonest-proxy python /app/proxy.py schedule <<'EOF'
2026-12-18T00:45+07:00 slow
2026-12-18T02:45+07:00 pass
EOF
```

Take it out, once `docker logs dishonest-proxy` is in the run folder:

```bash
cd <dir> && cat nginx.conf.before-402 > nginx.conf
docker exec <inference> nginx -t && docker exec <inference> nginx -s reload
docker rm -f dishonest-proxy
```

## Self-test

```bash
python3 -m unittest discover -s testing/dishonest-host -p 'test_*.py'
```
