#!/usr/bin/env bash
# Disposable loopback-only HTTPS backend. Paths live in an isolated container tmpfs.
set -euo pipefail
mkdir -p /tmp/probe-tls
openssl req -x509 -newkey rsa:2048 -nodes -days 1 \
  -subj "/CN=Codex offline probe CA" \
  -addext "basicConstraints=critical,CA:TRUE" \
  -keyout /tmp/probe-tls/ca.key -out /tmp/probe-tls/ca.crt >/dev/null 2>&1
openssl req -new -newkey rsa:2048 -nodes -subj "/CN=localhost" \
  -addext "subjectAltName=IP:127.0.0.1,DNS:localhost" \
  -keyout /tmp/probe-tls/server.key -out /tmp/probe-tls/server.csr >/dev/null 2>&1
openssl x509 -req -days 1 -copy_extensions copy \
  -in /tmp/probe-tls/server.csr -CA /tmp/probe-tls/ca.crt \
  -CAkey /tmp/probe-tls/ca.key -CAcreateserial \
  -out /tmp/probe-tls/server.crt >/dev/null 2>&1
