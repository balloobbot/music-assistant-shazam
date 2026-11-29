#!/bin/sh
# Run the test suite inside the real Music Assistant server image.
#
#   tools/container_test.sh [image]
#
# The checkout is mounted as a whole, and the provider is removed from the
# image's own providers package first: the tests import it from the checkout, and
# tests/test_files.py asserts that the server does not ship a provider with this
# domain.
set -eu

IMAGE=${1:-ghcr.io/music-assistant/server:beta}
NAME=ma-shazam-test
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PY=/app/venv/bin/python

docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" --entrypoint sleep "$IMAGE" infinity
trap 'docker rm -f "$NAME" >/dev/null 2>&1 || true' EXIT

SITE=$(docker exec "$NAME" "$PY" -c \
  'import pathlib, music_assistant; print(pathlib.Path(music_assistant.__file__).parent)')
docker exec "$NAME" sh -c "rm -rf $SITE/providers/shazam_nowplaying"

if docker exec "$NAME" "$PY" -m pip --version >/dev/null 2>&1; then
    docker exec "$NAME" "$PY" -m pip install -q --disable-pip-version-check \
        pytest pytest-asyncio
else
    docker exec "$NAME" /app/venv/bin/uv pip install -q --python "$PY" pytest pytest-asyncio
fi

tar -cf - -C "$ROOT" \
    --exclude=.venv --exclude=.git --exclude=__pycache__ --exclude=.pytest_cache \
    . | docker exec -i "$NAME" sh -c 'rm -rf /repo && mkdir -p /repo && tar -xf - -C /repo'
docker exec -w /repo "$NAME" "$PY" -m pytest tests -q -o asyncio_mode=auto
