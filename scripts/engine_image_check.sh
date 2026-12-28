#!/usr/bin/env bash
# The engine's image has to start by itself: no sources mounted over it, no database.
# docker-compose.yml mounts the sources, so an image that lacks part of the engine
# goes unnoticed there; docker-compose.prod.yml runs the image as it is.
#
#   bash scripts/engine_image_check.sh <image>
set -euo pipefail

image="$1"
name="oxy-engine-alone-$$"
trap 'docker rm -f "$name" "$name-redis" >/dev/null 2>&1; docker network rm "$name" >/dev/null 2>&1 || true' EXIT

# In production mode the engine needs a Redis with a password, so it gets one. No
# database answers at SUPABASE_URL: starting needs none.
redis_image="$(awk '/^  redis:/ { inside = 1 } inside && $1 == "image:" { print $2; exit }' docker-compose.prod.yml)"
docker network create "$name" >/dev/null
docker run -d --name "$name-redis" --network "$name" --network-alias redis \
  "$redis_image" redis-server --requirepass placeholder >/dev/null
docker run -d --name "$name" --network "$name" \
  -e ENVIRONMENT=production \
  -e SUPABASE_URL=http://127.0.0.1:9 -e SUPABASE_SERVICE_KEY=placeholder \
  -e REDIS_URL=redis://:placeholder@redis:6379/0 \
  "$image" >/dev/null

answered=no
for _ in $(seq 1 60); do
  if docker exec "$name" python -c \
      "import httpx; httpx.get('http://127.0.0.1:8000/health', timeout=10)" >/dev/null 2>&1; then
    answered=yes
    break
  fi
  [ "$(docker inspect -f '{{.State.Running}}' "$name")" = true ] || break
  sleep 1
done
if [ "$answered" != yes ]; then
  docker logs "$name" 2>&1 | tail -20
  echo "FAIL: the engine of $image did not answer on its own"
  exit 1
fi

# A folder that is only imported inside a function would not stop the start.
missing=""
for dir in packages/engine/*/; do
  part="$(basename "$dir")"
  case "$part" in tests | __pycache__ | venv) continue ;; esac
  docker exec "$name" test -d "/app/$part" || missing="$missing $part"
done
if [ -n "$missing" ]; then
  echo "FAIL: the image lacks:$missing"
  exit 1
fi
echo "the engine of $image starts on its own"
