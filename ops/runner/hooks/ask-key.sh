#!/usr/bin/env bash
# Ask root for the key: ask-key.sh load|drop. Prints nothing; the reason is in the journal on node15.
set -u
/usr/bin/python3 -I - "${1:-}" <<'PY'
import socket, sys
s = socket.socket(socket.AF_UNIX)
s.settimeout(30)
try:
    s.connect("/run/drift-key.sock")
    s.sendall(sys.argv[1].encode() + b"\n")
    s.shutdown(socket.SHUT_WR)
    sys.exit(s.makefile().read().strip() != "ok")
except OSError:
    sys.exit(1)
PY
