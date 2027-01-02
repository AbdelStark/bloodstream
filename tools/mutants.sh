#!/bin/bash
# Breaks a copy of the stream code in one way at a time and expects the power-cut tests to notice.
# A test suite that passes with the flush removed would prove nothing about the flush.
set -u
cd "$(dirname "$0")/.." || exit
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
  if [ -n "${5:-}" ]; then tests="$5"; else tests=60; fi
  (cd "$dir" && blood test --db "$dir/.db" server -k cut -k copy -k damage -k flush -k disk --engine native --shrink-probes 0 >log 2>&1
    BLOOD_TEST_TIMEOUT_MS=300000 blood test --db "$dir/.db" server -k cut -k copy --engine native --seeds "$tests" --shrink-probes 0 >>log 2>&1) &
}

# The same for the rules of a cluster, which take more lives of a cluster to notice.
rule() { # name, text to replace, replacement, seeds
  while [ "$(jobs -r | wc -l)" -ge "${JOBS:-4}" ]; do sleep 1; done
  mutant "$1" server/cluster.blood "$2" "$3" "${4:-1200}"
}

# The unchanged code must pass, or a catch means nothing.
mutant unchanged server/stream.blood 'if s.must_wait() { sync_file(s.active)? }' 'if s.must_wait() { sync_file(s.active)? }'
mutant no-flush server/stream.blood 'if s.must_wait() { sync_file(s.active)? }' 'if false { sync_file(s.active)? }'
mutant trust-the-cache server/stream.blood '    write_again(s, safe)?
' ''
mutant split-batches server/stream.blood 'if !r.more() {' 'if true {'
mutant no-checksum server/stream.blood 'if !r.intact(b) { break }' ''
mutant roll-without-flush server/stream.blood 'sync_file(s.active)?
        write_index(mut s)' 'write_index(mut s)'
mutant copy-without-flush server/copy.blood '{ s.unsynced = true; s.landing = true }' '{ note_flushed(mut s) }'
mutant answer-before-flush server/engine.blood 'let results = sync_files(files)' 'let results: Vec<Option<std.sys.IoError>> = [.None for _f in files]' 1200
mutant land-without-flush server/engine.blood 'let landed_all = sync_files(files)' 'let landed_all: Vec<Option<std.sys.IoError>> = [.None for _f in files]' 1200
mutant ship-before-flush server/stream.blood 's.sync == .Never { s.tail_addr }' 'true { s.tail_addr }'
mutant take-unchecked server/copy.blood 'if !r.intact(b) { fail Damaged { what: "the copy of segment $base is damaged" } }' ''
mutant no-watermark server/stream.blood 'if base + good < safe {' 'if false {'
rule vote-in-memory '    c.file.voted = voted.clone()
    save_cluster(e.dir, c.file)?' '    c.file.voted = voted.clone()'
rule keep-own-log '    if b.2 == cl.links.len() { return }' '    if b.2 <= cl.links.len() { return }'
rule take-shortest 'h.last_term == b.0 && h.end > b.1' 'h.last_term == b.0 && h.end < b.1'
rule vote-without-data '        cl.file.id = id.clone()
        e.lineage.id = id' '        cl.file.id = id.clone()
        cl.file.joined = true
        e.lineage.id = id'
rule join-at-once '    if k.life.is_empty() { return false }' '    if k.life.is_empty() { return false } else { return true }' 1
rule vote-after-damage '    c.file.joined = false
' ''
rule delete-at-once '{ at <= seen }' '{ true }'
rule new-term-for-deleted 't.begun = std.u64.MAX; continue }' 't.begun = t.stream.begin_term(cl.file.term); continue }'
rule confirm-before-listed '    if t.listed > roster || t.stream.failed { return }
' '' 1
rule forget-limits 't.change = .Some((roster_end, x.config))' ''
rule answer-after-the-fall 'for c in mut conns { if c.fd != -1 && !c.upstream &&' 'for c in mut conns { if c.fd == -7 && !c.upstream &&'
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
