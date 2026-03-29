#!/bin/sh
set -eu

ROOT_DIR=$(cd "$(dirname "$0")/.." && pwd)
DIST="$ROOT_DIR/lzc-dist"
RUNTIME_DIR="$DIST/runtime/jre"
LZC_DIR="$DIST/lzc"
JAR_DEST="$DIST/halo.jar"

JRE_URL_DEFAULT="https://download.bell-sw.com/java/21.0.6+10/bellsoft-jre21.0.6+10-linux-amd64.tar.gz"
JRE_URL="${LZC_JRE_URL:-$JRE_URL_DEFAULT}"
USE_MIRROR="${LZC_USE_MAVEN_MIRROR:-1}"
JAVA_HOME="${LZC_JAVA_HOME:-${JAVA_HOME:-}}"

ensure_build_jdk() {
  if [ -n "${JAVA_HOME:-}" ] && [ -x "$JAVA_HOME/bin/java" ]; then
    PATH="$JAVA_HOME/bin:$PATH"
    export PATH JAVA_HOME
  fi

  if command -v java >/dev/null 2>&1; then
    JAVA_VERSION=$(java -version 2>&1 | awk -F '"' '/version/ {print $2}')
    JAVA_MAJOR=$(echo "$JAVA_VERSION" | awk -F. '{if ($1=="1") print $2; else print $1}')
    if [ -n "$JAVA_MAJOR" ] && [ "$JAVA_MAJOR" -ge 17 ]; then
      return 0
    fi
  fi

  if command -v /usr/libexec/java_home >/dev/null 2>&1; then
    JAVA_HOME=$(/usr/libexec/java_home -v 21 2>/dev/null || /usr/libexec/java_home -v 17 2>/dev/null || true)
    if [ -n "${JAVA_HOME:-}" ] && [ -x "$JAVA_HOME/bin/java" ]; then
      PATH="$JAVA_HOME/bin:$PATH"
      export PATH JAVA_HOME
      return 0
    fi
  fi

  echo "A JDK 17+ is required to run Gradle."
  echo "Set LZC_JAVA_HOME (or JAVA_HOME) to a JDK 17/21 path and retry."
  exit 1
}

build_ui_dist() {
  if ! command -v corepack >/dev/null 2>&1; then
    echo "corepack not found. Install Node.js with corepack support first."
    exit 1
  fi

  corepack enable >/dev/null 2>&1 || true
  corepack prepare pnpm@10.12.4 --activate >/dev/null 2>&1 || true

  if ! command -v pnpm >/dev/null 2>&1; then
    echo "pnpm not found after corepack activation."
    exit 1
  fi

  (
    cd "$ROOT_DIR/ui"
    pnpm install --frozen-lockfile
    pnpm build:packages
    pnpm build
  )
}

rm -rf "$DIST"
mkdir -p "$RUNTIME_DIR" "$LZC_DIR"

cd "$ROOT_DIR"
ensure_build_jdk

echo "[1/6] build ui dist"
build_ui_dist

echo "[2/6] build bootJar"
if [ "$USE_MIRROR" = "1" ]; then
  INIT_SCRIPT=$(mktemp)
  cat > "$INIT_SCRIPT" <<'GRADLEINIT'
allprojects {
    repositories {
        all { repo ->
            if (repo instanceof MavenArtifactRepository) {
                def u = repo.url.toString()
                if (u.contains('repo.maven.apache.org/maven2') || u.contains('repo1.maven.org/maven2')) {
                    repo.url = uri('https://maven.aliyun.com/repository/public')
                }
            }
        }
    }
}
GRADLEINIT
  ./gradlew -I "$INIT_SCRIPT" :application:bootJar
  rm -f "$INIT_SCRIPT"
else
  ./gradlew :application:bootJar
fi

JAR_FILE=$(ls -t "$ROOT_DIR"/application/build/libs/*.jar 2>/dev/null | grep -v -- '-plain.jar' | head -n 1 || true)
if [ -z "$JAR_FILE" ]; then
  echo "bootJar not found under application/build/libs"
  exit 1
fi

echo "[3/6] copy runtime jar"
cp "$JAR_FILE" "$JAR_DEST"
cp "$ROOT_DIR/lzc/run.sh" "$LZC_DIR/run.sh"
chmod +x "$LZC_DIR/run.sh" || true

echo "[4/6] download jre"
TMP_JRE_TGZ=$(mktemp)
if command -v curl >/dev/null 2>&1; then
  curl -fL "$JRE_URL" -o "$TMP_JRE_TGZ"
elif command -v wget >/dev/null 2>&1; then
  wget -O "$TMP_JRE_TGZ" "$JRE_URL"
else
  echo "curl/wget not found"
  exit 1
fi

echo "[5/6] extract jre"
tar -xzf "$TMP_JRE_TGZ" -C "$RUNTIME_DIR" --strip-components=1
rm -f "$TMP_JRE_TGZ"

if [ ! -x "$RUNTIME_DIR/bin/java" ]; then
  echo "embedded java not found after extraction"
  exit 1
fi

echo "[6/6] copy docs"
cp "$ROOT_DIR/LICENSE" "$DIST/" || true
cp "$ROOT_DIR/README.md" "$DIST/" || true

echo "package staging ready: $DIST"
