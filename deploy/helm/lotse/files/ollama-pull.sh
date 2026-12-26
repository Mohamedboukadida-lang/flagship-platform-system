#!/bin/sh
# Init container: make sure every model named as an argument is on the volume. A model that is
# already there is not fetched again, so a restart needs no network.
set -eu
ollama serve >/tmp/ollama-serve.log 2>&1 &
server=$!
trap 'kill "$server" 2>/dev/null || true' EXIT
tries=0
until ollama list >/dev/null 2>&1; do
  tries=$((tries + 1))
  if [ "$tries" -gt 60 ]; then
    echo "ollama did not start within 60 s" >&2
    cat /tmp/ollama-serve.log >&2
    exit 1
  fi
  sleep 1
done
for model in "$@"; do
  if ollama show "$model" >/dev/null 2>&1; then
    echo "present: $model"
  else
    echo "pulling: $model"
    ollama pull "$model"
  fi
done
