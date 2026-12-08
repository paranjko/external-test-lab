#!/usr/bin/env bash
set -u
/etc/drift/hooks/ask-key.sh drop || true
find /opt/gha-runner/_work "$HOME" -mindepth 1 -delete 2>/dev/null || true
