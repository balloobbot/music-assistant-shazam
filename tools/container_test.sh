#!/bin/sh
# Run the Music Assistant integration tests inside the real server image.
#
#   tools/container_test.sh [image]
#
# Copies the provider into the server's providers package and runs the
# MA-dependent tests with the image's own Python, so the tests see the same
# base classes the provider will run against.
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
echo "providers dir: $SITE/providers"

docker cp "$ROOT/custom_components/shazam_nowplaying" "$NAME:$SITE/providers/shazam_nowplaying"
if docker exec "$NAME" "$PY" -m pip --version >/dev/null 2>&1; then
    docker exec "$NAME" "$PY" -m pip install -q --disable-pip-version-check \
        shazamio==0.9.0 pytest pytest-asyncio
else
    docker exec "$NAME" uv pip install -q --python "$PY" shazamio==0.9.0 pytest pytest-asyncio
fi
docker cp "$ROOT/tests/test_provider_ma.py" "$NAME:/tmp/test_provider_ma.py"
docker exec -w /tmp "$NAME" "$PY" -m pytest test_provider_ma.py -q -o asyncio_mode=auto
