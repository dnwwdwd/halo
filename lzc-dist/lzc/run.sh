#!/bin/sh
set -eu

APP_DIR="/lzcapp/pkg/content"
JAVA_HOME="$APP_DIR/runtime/jre"
JAVA_BIN="$JAVA_HOME/bin/java"
JAR_PATH="$APP_DIR/halo.jar"
PORT="${PORT:-8090}"
HALO_WORK_DIR="${HALO_WORK_DIR:-/lzcapp/var/halo}"

if [ ! -x "$JAVA_BIN" ]; then
  echo "embedded java not found: $JAVA_BIN"
  exit 1
fi

if [ ! -f "$JAR_PATH" ]; then
  echo "halo jar not found: $JAR_PATH"
  exit 1
fi

mkdir -p "$HALO_WORK_DIR"

# shellcheck disable=SC2086
exec "$JAVA_BIN" ${JAVA_OPTS:-} \
  -Dfile.encoding=UTF-8 \
  -jar "$JAR_PATH" \
  --server.port="$PORT" \
  --halo.work-dir="$HALO_WORK_DIR"
