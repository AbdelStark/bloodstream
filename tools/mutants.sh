#!/bin/sh
# Breaks a copy of the stream code in one way at a time and expects the power-cut tests to notice.
# A test suite that passes with the flush removed would prove nothing about the flush.
set -u
cd "$(dirname "$0")/.."
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
bad=0

mutant() { # name, file, text to replace, replacement
  dir="$work/$1"
  mkdir "$dir" && cp -R core server workspace.blood "$dir/"
  sed -i.orig 's/members: .*/members: ["core", "server"]/' "$dir/workspace.blood"
  python3 - "$dir/$2" "$3" "$4" <<'PY' || exit 2
import sys
path, old, new = sys.argv[1:]
text = open(path).read()
if text.count(old) != 1:
    sys.exit(f"{path}: expected the text once: {old}")
open(path, "w").write(text.replace(old, new))
PY
  (cd "$dir" && blood test --db "$dir/.db" server -k cut -k copy -k damage --engine native --shrink-probes 0 >log 2>&1
    blood test --db "$dir/.db" server -k cut -k copy --engine native --seeds 60 --shrink-probes 0 >>log 2>&1) &
}

# The unchanged code must pass, or a catch means nothing.
mutant unchanged server/stream.blood 'if wait { sync_file(s.active)? }' 'if wait { sync_file(s.active)? }'
mutant no-flush server/stream.blood 'if wait { sync_file(s.active)? }' ''
mutant split-batches server/stream.blood 'if !r.more() {' 'if true {'
mutant no-checksum server/stream.blood 'if !r.intact(b) { break }' ''
mutant roll-without-flush server/stream.blood 'sync_file(s.active)?
        write_index(mut s)' 'write_index(mut s)'
mutant copy-without-flush server/copy.blood 'write_file(s.active, piece.addr - piece.base, b)?
            sync_file(s.active)?' 'write_file(s.active, piece.addr - piece.base, b)?'
mutant ship-before-flush server/stream.blood 's.sync == .Never { s.tail_addr }' 'true { s.tail_addr }'
mutant take-unchecked server/copy.blood 'if !r.intact(b) { fail Damaged { what: "the copy of segment $base is damaged" } }' ''
mutant no-watermark server/stream.blood 'if base + good < safe {' 'if false {'
wait
for dir in "$work"/*/; do
  name=$(basename "$dir")
  if [ "$name" = unchanged ]; then
    if [ "$(grep -c '^ok .*failed=0.*refused=0' "$dir/log")" = 2 ]; then echo "passes   $name"; else echo "BROKEN   $name"; tail -20 "$dir/log"; bad=1; fi
  elif grep -q 'refused=0' "$dir/log" && grep -q 'fail cases' "$dir/log"; then
    echo "caught   $name"
  else
    echo "MISSED   $name"; tail -5 "$dir/log"; bad=1
  fi
done
exit $bad
