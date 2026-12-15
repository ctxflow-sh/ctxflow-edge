#!/usr/bin/env bash
# End-to-end smoke test of the collector image: receiver authentication and optional TLS.
# Usage: collector/smoke-test.sh [image]   (default: ctxflow-collector:ci)
# Needs docker, curl and openssl. The core endpoint is a dummy: only acceptance at the receiver is tested.
set -euo pipefail

IMAGE="${1:-ctxflow-collector:ci}"
TOKEN="smoke-token"
NAME="ctxflow-smoke-$$"
CERTS="$(mktemp -d)"
FAILS=0

cleanup() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  rm -rf "$CERTS"
}
trap cleanup EXIT

check() { # check <description> <expected> <actual>
  if [[ "$2" == "$3" ]]; then
    echo "ok:   $1 ($3)"
  else
    echo "FAIL: $1 (expected $2, got $3)"
    FAILS=$((FAILS + 1))
  fi
}

host_port() { docker port "$NAME" "$1/tcp" | head -n1 | sed 's/.*://'; }

# start_collector [--env KEY=VALUE]... -- [collector args]
start_collector() {
  local envs=()
  while [[ "$1" != "--" ]]; do envs+=(-e "$2"); shift 2; done
  shift
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  docker run -d --name "$NAME" -p 127.0.0.1::4317 -p 127.0.0.1::4318 -p 127.0.0.1::13133 \
    -e CTXFLOW_CORE_ENDPOINT=https://core.invalid -e CTXFLOW_API_KEY=smoke-key \
    "${envs[@]}" "$IMAGE" "$@" >/dev/null
  local port
  for _ in $(seq 1 50); do
    port="$(host_port 13133 2>/dev/null || true)"
    if [[ -n "$port" ]] && curl -fs "http://127.0.0.1:$port/" >/dev/null 2>&1; then return 0; fi
    sleep 0.2
  done
  echo "collector did not become healthy:"; docker logs "$NAME" 2>&1 | tail -20
  return 1
}

# status <curl args...>: HTTP status of an empty OTLP/HTTP export, 000 when the connection fails.
status() {
  curl -s -o /dev/null -w '%{http_code}' --max-time 10 -X POST -H 'Content-Type: application/x-protobuf' \
    --data-binary '' "$@" || true
}

# grpc_status <extra curl args...>: grpc-status of an empty Export call (5-byte empty gRPC frame).
grpc_status() {
  printf '\0\0\0\0\0' | curl -s --http2-prior-knowledge --max-time 10 -D - -o /dev/null \
    -H 'Content-Type: application/grpc' -H 'TE: trailers' --data-binary @- "$@" \
    "http://127.0.0.1:$(host_port 4317)/opentelemetry.proto.collector.trace.v1.TraceService/Export" \
    | tr -d '\r' | awk -F': ' 'tolower($1) == "grpc-status" { print $2 }' | tail -n1
}

echo "== Plain (no TLS)"
start_collector --env "CTXFLOW_COLLECTOR_TOKEN=$TOKEN" --
URL="http://127.0.0.1:$(host_port 4318)/v1/traces"
check "HTTP without token is rejected" 401 "$(status "$URL")"
check "HTTP with a wrong token is rejected" 401 "$(status -H 'Authorization: Bearer wrong' "$URL")"
check "HTTP with the valid token is accepted" 200 "$(status -H "Authorization: Bearer $TOKEN" "$URL")"
check "gRPC without token is Unauthenticated (16)" 16 "$(grpc_status)"
check "gRPC with a wrong token is Unauthenticated (16)" 16 "$(grpc_status -H 'authorization: Bearer wrong')"
check "gRPC with the valid token is accepted (0)" 0 "$(grpc_status -H "authorization: Bearer $TOKEN")"
check "health check needs no token" 200 "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$(host_port 13133)/")"

echo "== Fail closed: the collector must not start without a token"
for label in unset empty; do
  envs=(); [[ "$label" == empty ]] && envs=(-e CTXFLOW_COLLECTOR_TOKEN=)
  code=0
  docker run --rm --name "$NAME-$label" -e CTXFLOW_CORE_ENDPOINT=https://core.invalid \
    -e CTXFLOW_API_KEY=smoke-key "${envs[@]}" "$IMAGE" >/dev/null 2>&1 || code=$?
  [[ "$code" -ne 0 ]] && code=nonzero
  check "token $label: collector exits with an error" nonzero "$code"
done

echo "== TLS overlay (self-signed certificate)"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=localhost' \
  -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1' \
  -keyout "$CERTS/tls.key" -out "$CERTS/tls.crt" >/dev/null 2>&1
chmod 755 "$CERTS" && chmod 644 "$CERTS"/tls.*   # the image runs as a non-root user
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" -p 127.0.0.1::4317 -p 127.0.0.1::4318 -p 127.0.0.1::13133 \
  -v "$CERTS:/certs:ro" \
  -e CTXFLOW_CORE_ENDPOINT=https://core.invalid -e CTXFLOW_API_KEY=smoke-key \
  -e "CTXFLOW_COLLECTOR_TOKEN=$TOKEN" \
  -e CTXFLOW_COLLECTOR_TLS_CERT_FILE=/certs/tls.crt -e CTXFLOW_COLLECTOR_TLS_KEY_FILE=/certs/tls.key \
  "$IMAGE" --config=/etc/ctxflow/config.yaml --config=/etc/ctxflow/config.tls.yaml >/dev/null
for _ in $(seq 1 50); do
  curl -fs "http://127.0.0.1:$(host_port 13133)/" >/dev/null 2>&1 && break
  sleep 0.2
done
TLS_PORT="$(host_port 4318)"
TLS_URL="https://localhost:$TLS_PORT/v1/traces"
RESOLVE=(--resolve "localhost:$TLS_PORT:127.0.0.1" --cacert "$CERTS/tls.crt")
check "HTTPS with the valid token is accepted" 200 "$(status "${RESOLVE[@]}" -H "Authorization: Bearer $TOKEN" "$TLS_URL")"
check "HTTPS without token is rejected" 401 "$(status "${RESOLVE[@]}" "$TLS_URL")"
plain="$(status -H "Authorization: Bearer $TOKEN" "http://127.0.0.1:$TLS_PORT/v1/traces")"
[[ "$plain" =~ ^2 ]] && plain=accepted || plain=refused
check "plain HTTP to the TLS port is not accepted" refused "$plain"

if [[ "$FAILS" -ne 0 ]]; then
  echo "$FAILS check(s) failed"
  exit 1
fi
echo "all checks passed"
