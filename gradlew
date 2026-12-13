#!/bin/sh
set -eu
cd "$(dirname -- "$(readlink -f -- "$0")")"
. ./gradle/jdk.sh
exec "$JAVA_HOME/bin/java" -classpath gradle/wrapper/gradle-wrapper.jar org.gradle.wrapper.GradleWrapperMain "$@"
