#!/bin/sh
# Runs the setup script of deploy/terraform/aws on three machines with Amazon Linux and systemd, as
# containers with a loop device for a volume and without AWS. Then kills the server on one, rotates the
# tokens, and replaces a machine while its volume stays. Needs root.
# Usage: tests/aws.sh dist/bloodstream-*-linux-musl.tar.gz [IMAGE]
# IMAGE is another image with systemd, for where the packages of Amazon cannot be reached.
set -eu
cd "$(dirname "$0")/.."
archive=$(realpath "$1")
work=$(mktemp -d)
net=10.231.7
servers=$net.11:7433,$net.12:7433,$net.13:7433
cleanup() {
  code=$?
  if [ "$code" != 0 ]; then
    for n in a b c; do echo "--- $n"; docker exec "bs-$n" journalctl --no-pager --unit bloodstream --unit setup | tail -40 || true; done
  fi
  docker rm --force bs-a bs-b bs-c > /dev/null 2>&1 || true
  docker network rm bs-aws > /dev/null 2>&1 || true
  for n in a b c; do if [ -s "$work/loop-$n" ]; then losetup --detach "$(cat "$work/loop-$n")" || true; fi; done
  rm -rf "$work"
  exit "$code"
}
trap cleanup EXIT
say() { echo; echo "== $*"; }

if [ $# -gt 1 ]; then docker tag "$2" bs-aws; else docker build --quiet --tag bs-aws - > /dev/null <<'E2'
FROM amazonlinux:2023
RUN dnf install -qy systemd systemd-udev util-linux e2fsprogs shadow-utils tar gzip diffutils
# What the real image has and AWS answers.
RUN printf '#!/bin/sh\nwhile [ $# -gt 0 ]; do if [ "$1" = --name ]; then cat "/fake$2"; fi; shift; done\n' > /usr/local/bin/aws && chmod 755 /usr/local/bin/aws
CMD ["/usr/sbin/init"]
E2
fi
docker network create --subnet $net.0/24 bs-aws > /dev/null

mkdir "$work/fake"
rotate() {
  token=bs_$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
  printf '[{"name": "all", "sha256": "%s", "role": "admin", "streams": []}%s]' "$(printf %s "$token" | sha256sum | cut -d' ' -f1)" "${1:-}" > "$work/fake/tokens"
}
rotate
member=$token
keep=", {\"name\": \"members\", \"sha256\": \"$(printf %s "$member" | sha256sum | cut -d' ' -f1)\", \"role\": \"replica\", \"streams\": []}"
printf %s "$member" > "$work/fake/follow"

# machine NAME ADDRESS: a new machine with the volume of that member.
machine() {
  [ -f "$work/volume-$1" ] || { truncate -s 1G "$work/volume-$1"; losetup --find --show "$work/volume-$1" > "$work/loop-$1"; }
  {
    cat <<VARS
#!/bin/bash
export NODE='$1' CLUSTER='a=$net.11:7433,b=$net.12:7433,c=$net.13:7433' ADDRESS='$2' DEVICE='$(cat "$work/loop-$1")'
export RELEASE_URL='file:///release.tar.gz' RELEASE_SHA256='$(sha256sum "$archive" | cut -d' ' -f1)'
export TOKENS_PARAMETER='/tokens' FOLLOW_PARAMETER='/follow' AWS_REGION='none' ELECTION_MS='1000' MAX_BYTES='800000000'
VARS
    cat deploy/terraform/aws/setup.sh
  } > "$work/setup-$1"
  docker run --detach --name "bs-$1" --hostname "$1" --network bs-aws --ip "$2" --privileged --cgroupns private \
    --tmpfs /run --tmpfs /tmp --volume "$archive:/release.tar.gz:ro" --volume "$work/fake:/fake:ro" --volume "$work/setup-$1:/setup:ro" bs-aws > /dev/null
  for _ in $(seq 60); do docker exec "bs-$1" systemctl is-system-running 2> /dev/null | grep -q "running\|degraded" && break; sleep 1; done
  # As cloud-init does it, once and before anything of bloodstream is there.
  printf '[Service]\nType=oneshot\nExecStart=/bin/bash /setup\n' | docker exec --interactive "bs-$1" tee /etc/systemd/system/setup.service > /dev/null
  docker exec "bs-$1" systemctl daemon-reload
  docker exec "bs-$1" systemctl start setup
}
ready() { for _ in $(seq 60); do if curl -fsS --noproxy '*' "http://$1:7434/readyz" > /dev/null 2>&1; then return; fi; sleep 1; done; echo "$1 is not ready" >&2; exit 1; }
primary() { for p in a:11 b:12 c:13; do if curl -fsS --noproxy '*' "http://$net.${p#*:}:7434/metrics" | grep -q '^bloodstream_cluster_primary 1'; then echo "$p"; fi; done; }
witness() { PYTHONPATH=clients/python BLOODSTREAM_TOKEN=$token python3 tests/witness.py "$1" "$servers"; }

say "three new machines"
machine a $net.11 & one=$!
machine b $net.12 & two=$!
machine c $net.13 & three=$!
wait $one; wait $two; wait $three
for i in 11 12 13; do ready $net.$i; done
docker exec bs-a systemd-analyze security --no-pager bloodstream | tail -1 || true

say "the server of the primary is killed, and systemd brings it back"
witness 12 & w=$!
sleep 4
p=$(primary)
docker exec "bs-${p%:*}" systemctl kill --kill-whom main --signal KILL bloodstream
wait $w
ready "$net.${p#*:}"

say "new tokens"
old=$token
rotate "$keep"
for n in a b c; do docker exec "bs-$n" systemctl start bloodstream-tokens; done
witness 2
if BLOODSTREAM_TOKEN=$old PYTHONPATH=clients/python python3 -c "
import bloodstream as bs
bs.connect('$net.11', token='$old').create_stream('no')" 2> "$work/refused"; then echo "the old token still has its rights" >&2; exit 1; fi

say "a machine is replaced, and its volume stays"
witness 25 & w=$!
sleep 3
p=$(primary)
docker stop --time 30 "bs-${p%:*}" > /dev/null
docker rm "bs-${p%:*}" > /dev/null
machine "${p%:*}" "$net.${p#*:}"
docker exec "bs-${p%:*}" journalctl --no-pager --unit setup | grep "has a ext4 file system"
wait $w
ready "$net.${p#*:}"
echo; echo ok
