#!/bin/sh
# Builds dist/bloodstream-<version>-<target>.tar.gz for this machine.
# Usage: tools/release.sh 0.2.0
set -eu
cd "$(dirname "$0")/.."
version=$1
plain=${version%%-*}

for file in core/package.blood server/package.blood client/package.blood cli/package.blood; do
  grep -q "^    version: \"$plain\"$" "$file" || { echo "$file does not have version $plain" >&2; exit 1; }
done
grep -q "VERSION: str = \"$plain\"" server/engine.blood || { echo "server/engine.blood does not have version $plain" >&2; exit 1; }
grep -q "version: \"$plain\"" cli/args.blood || { echo "cli/args.blood does not have version $plain" >&2; exit 1; }
grep -q "^version = \"$plain\"$" clients/python/pyproject.toml || { echo "clients/python/pyproject.toml does not have version $plain" >&2; exit 1; }
grep -q "\"version\": \"$plain\"" clients/typescript/package.json || { echo "clients/typescript/package.json does not have version $plain" >&2; exit 1; }

grep -q "^version: $plain$" deploy/helm/bloodstream/Chart.yaml && grep -q "^appVersion: $plain$" deploy/helm/bloodstream/Chart.yaml || { echo "deploy/helm/bloodstream/Chart.yaml does not have version $plain" >&2; exit 1; }
grep -q "bloodstream:$plain}" deploy/compose/compose.yaml || { echo "deploy/compose/compose.yaml does not have version $plain" >&2; exit 1; }

toolchain=$(python3 -c 'import os, shutil; print(os.path.dirname(os.path.realpath(shutil.which("blood"))))')
case "$(uname -s)-$(uname -m)" in
  # Static, so that it runs on every distribution and in an empty container.
  # Link time optimization needs LLD there.
  Linux-x86_64) target=x86_64-unknown-linux-musl; lto='--lto thin'; export BLOOD_CPU=generic ;;
  Darwin-arm64) target=aarch64-apple-darwin; lto= ;;
  *) echo "no release for $(uname -s) $(uname -m)" >&2; exit 1 ;;
esac

name=bloodstream-$version-$target
rm -rf "dist/$name"
mkdir -p "dist/$name/third-party"
blood build bloodstream.cli.main --release $lto --target "$target" -o "dist/$name/bloodstream"
cp -R LICENSE-MIT LICENSE-APACHE README.md CHANGELOG.md deploy "dist/$name"
# The binary contains the Blood runtime and standard library, with Unicode data.
cp "$toolchain/LICENSE" "$toolchain/THIRD-PARTY-NOTICES.md" "$toolchain/UNICODE-LICENSE.txt" "dist/$name/third-party"
if [ "$target" = x86_64-unknown-linux-musl ]; then
  cp /usr/share/doc/musl-dev/copyright "dist/$name/third-party/MUSL-LICENSE.txt"
fi
tar -czf "dist/$name.tar.gz" -C dist "$name"
echo "dist/$name.tar.gz"
