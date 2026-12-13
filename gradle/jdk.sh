# Shared by the Gradle wrapper and the CLI. Prefer an explicit installation.
JAVA_HOME=${LEGADO_JDK:-${JAVA_HOME:-}}
if [ -z "$JAVA_HOME" ]; then
    for candidate in /usr/lib/jvm/*; do
        if [ -x "$candidate/bin/javac" ] && grep -qs '^JAVA_VERSION="21[."]' "$candidate/release"; then
            JAVA_HOME=$candidate
            break
        fi
    done
    if [ -z "$JAVA_HOME" ] && command -v javac >/dev/null 2>&1; then
        JAVA_HOME=$(dirname -- "$(dirname -- "$(readlink -f -- "$(command -v javac)")")")
    fi
fi
if [ ! -x "$JAVA_HOME/bin/javac" ] || ! grep -qs '^JAVA_VERSION="21[."]' "$JAVA_HOME/release"; then
    echo 'legado-cli requires JDK 21. Set LEGADO_JDK or JAVA_HOME to its installation directory.' >&2
    exit 2
fi
export JAVA_HOME
