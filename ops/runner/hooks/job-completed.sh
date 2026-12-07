#!/usr/bin/env bash
set -u
find /opt/gha-runner/_work "$HOME" -mindepth 1 -delete 2>/dev/null || true
