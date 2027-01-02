#!/bin/sh
# Builds the container image from a release archive.
# Usage: tools/image.sh dist/bloodstream-0.2.0-x86_64-unknown-linux-musl.tar.gz bloodstream:0.2.0
set -eu
cd "$(dirname "$0")/.."
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
tar -xzf "$1" -C "$work" --strip-components 1
mkdir "$work/empty"
docker build --label org.opencontainers.image.source=https://github.com/AbdelStark/bloodstream \
  --label org.opencontainers.image.licenses="MIT OR Apache-2.0" -f deploy/Dockerfile -t "$2" "$work"
