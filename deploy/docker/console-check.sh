#!/usr/bin/env bash
# Checks a built console image: deep links, caching, security headers, a read-only root, and
# a refused LOTSE_CONNECT_SRC. Usage: deploy/docker/console-check.sh lotse-console:ci
# Needs Docker and curl; uses 127.0.0.1:18080.
set -euo pipefail
IMAGE="$1"
URL=http://127.0.0.1:18080
BUCKET=https://lotse-files-check.s3.eu-central-1.amazonaws.com
fail() { echo "FAIL: $*" >&2; exit 1; }
# header <file> <name>: the value of one response header, without the line end.
header() { grep -i "^$2:" "$1" | head -1 | cut -d' ' -f2- | tr -d '\r'; }

test "$(docker run --rm --entrypoint id "$IMAGE" -u)" = "101" || fail "the image does not run as uid 101"

# As in the cluster: read-only root, writable /tmp and /etc/nginx/conf.d only.
cid=$(docker run -d --read-only --tmpfs /tmp --tmpfs /etc/nginx/conf.d:uid=101,gid=101 \
  -e LOTSE_CONNECT_SRC="$BUCKET" -p 127.0.0.1:18080:8080 "$IMAGE")
trap 'docker rm -f "$cid" > /dev/null' EXIT
for _ in $(seq 1 30); do curl -sf -o /dev/null "$URL/" && break; sleep 0.5; done
dir=$(mktemp -d)

# A deep link and a reload get the app, never cached.
curl -s -D "$dir/deep.h" -o "$dir/deep.html" "$URL/chat/0190a4c2-0000-7000-8000-000000000000?x=1"
grep -q '^HTTP/1.1 200' "$dir/deep.h" || fail "deep link: $(head -1 "$dir/deep.h")"
case "$(header "$dir/deep.h" content-type)" in text/html*) ;; *) fail "deep link is not HTML" ;; esac
grep -q '<div id="root">' "$dir/deep.html" || fail "deep link did not return index.html"
test "$(header "$dir/deep.h" cache-control)" = "no-cache" || fail "index.html may be cached"

# The hashed assets are cached for a year.
asset=$(grep -o '/assets/index-[A-Za-z0-9_-]*\.js' "$dir/deep.html" | head -1)
test -n "$asset" || fail "index.html names no script"
curl -s -D "$dir/asset.h" -o /dev/null "$URL$asset"
grep -q '^HTTP/1.1 200' "$dir/asset.h" || fail "$asset: $(head -1 "$dir/asset.h")"
case "$(header "$dir/asset.h" content-type)" in *javascript*) ;; *) fail "$asset is not JavaScript" ;; esac
test "$(header "$dir/asset.h" cache-control)" = "public, max-age=31536000, immutable" \
  || fail "$asset: cache-control is $(header "$dir/asset.h" cache-control)"

# A missing asset is a 404, never index.html served as a script.
curl -s -D "$dir/missing.h" -o /dev/null "$URL/assets/missing-0000.js"
grep -q '^HTTP/1.1 404' "$dir/missing.h" || fail "missing asset: $(head -1 "$dir/missing.h")"

# Security headers on every response, the 404 included.
for h in deep asset missing; do
  csp=$(header "$dir/$h.h" content-security-policy)
  for part in "default-src 'none'" "script-src 'self'" "connect-src 'self' $BUCKET;" \
    "frame-ancestors 'none'" "require-trusted-types-for 'script'"; do
    case "$csp" in *"$part"*) ;; *) fail "$h: the CSP lacks $part: $csp" ;; esac
  done
  test "$(header "$dir/$h.h" x-content-type-options)" = "nosniff" || fail "$h: no nosniff"
  test "$(header "$dir/$h.h" referrer-policy)" = "no-referrer" || fail "$h: referrer policy"
  test "$(header "$dir/$h.h" x-frame-options)" = "DENY" || fail "$h: X-Frame-Options"
  test "$(header "$dir/$h.h" server)" = "nginx" || fail "$h: server header $(header "$dir/$h.h" server)"
done

# A value that would change the CSP stops the container before nginx starts. If it were
# accepted, nginx would keep running, so wait 10 s at most.
bad=$(docker run -d -e LOTSE_CONNECT_SRC="https://ok.example; script-src *" "$IMAGE")
trap 'docker rm -f "$cid" "$bad" > /dev/null' EXIT
for _ in $(seq 1 20); do
  test "$(docker inspect -f '{{.State.Running}}' "$bad")" = "false" && break
  sleep 0.5
done
test "$(docker inspect -f '{{.State.Running}} {{.State.ExitCode}}' "$bad")" = "false 1" \
  || fail "a bad LOTSE_CONNECT_SRC was accepted"
docker logs "$bad" 2>&1 | grep -q "LOTSE_CONNECT_SRC: not an origin" || fail "no reason given for the refusal"

echo "console image checks passed"
