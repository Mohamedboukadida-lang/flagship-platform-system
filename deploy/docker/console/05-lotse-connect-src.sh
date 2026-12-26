#!/bin/sh
# Runs before the templates are filled in: LOTSE_CONNECT_SRC goes into the CSP header, so it
# may hold only origins (scheme, host, optional port), separated by spaces.
set -eu
set -f
for origin in ${LOTSE_CONNECT_SRC:-}; do
  if ! printf '%s\n' "$origin" | grep -Eqx 'https?://[a-z0-9.-]+(:[0-9]{1,5})?'; then
    echo "LOTSE_CONNECT_SRC: not an origin: $origin" >&2
    exit 1
  fi
done
