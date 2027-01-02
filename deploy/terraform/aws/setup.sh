# Runs as root at the first start of an instance. main.tf puts the variables in front of it, and
# tests/aws.sh runs it on Amazon Linux without AWS.
set -euo pipefail

say() { echo "bloodstream setup: $*"; }

# The volume comes some seconds after the instance. It is formatted only if it is empty: a new instance
# of an old member finds its data.
for _ in $(seq 300); do if [ -e "$DEVICE" ]; then break; fi; sleep 1; done
if [ ! -e "$DEVICE" ]; then say "$DEVICE never came"; exit 1; fi
if kind=$(blkid --probe --match-tag TYPE --output value "$DEVICE"); then
  say "$DEVICE has a $kind file system"
elif [ $? = 2 ]; then
  say "formatting $DEVICE"
  mkfs.ext4 -q -L bloodstream "$DEVICE"
else
  say "cannot tell whether $DEVICE is empty"
  exit 1
fi
mkdir -p /var/lib/bloodstream
uuid=$(blkid --probe --match-tag UUID --output value "$DEVICE")
echo "UUID=$uuid /var/lib/bloodstream ext4 noatime,nofail 0 2" >> /etc/fstab
systemctl daemon-reload
mount "$DEVICE" /var/lib/bloodstream

say "getting $RELEASE_URL"
work=$(mktemp -d)
curl --fail --silent --show-error --location --retry 10 --retry-all-errors --output "$work/release.tar.gz" "$RELEASE_URL"
echo "$RELEASE_SHA256  $work/release.tar.gz" | sha256sum --check --strict
tar -xzf "$work/release.tar.gz" -C "$work" --strip-components 1 --no-same-owner
install -m 755 "$work/bloodstream" /usr/local/bin/bloodstream
install -m 644 "$work/deploy/bloodstream.service" /etc/systemd/system/bloodstream.service
rm -rf "$work"

id bloodstream > /dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin bloodstream
# The ids can differ from those of the instance before.
chown -R bloodstream:bloodstream /var/lib/bloodstream
chmod 700 /var/lib/bloodstream
install -d -m 750 -g bloodstream /etc/bloodstream

# Brings the tokens from the parameter store, and says whether something changed.
cat > /usr/local/sbin/bloodstream-tokens <<EOF
#!/bin/bash
set -euo pipefail
umask 077
get() { aws ssm get-parameter --region '$AWS_REGION' --with-decryption --name "\$1" --query Parameter.Value --output text; }
new=\$(mktemp -d /etc/bloodstream/new.XXXXXX)
trap 'rm -rf "\$new"' EXIT
get '$TOKENS_PARAMETER' > "\$new/tokens.json"
printf 'BLOODSTREAM_FOLLOW_TOKEN=%s\n' "\$(get '$FOLLOW_PARAMETER')" > "\$new/environment"
put() {
  if cmp -s "\$new/\$1" "/etc/bloodstream/\$1"; then return 1; fi
  chown root:bloodstream "\$new/\$1"
  chmod 640 "\$new/\$1"
  mv "\$new/\$1" "/etc/bloodstream/\$1"
}
# The server reads the file of the tokens again. The token for the others it only reads at its start, so
# the next restart takes that one.
if put tokens.json && systemctl is-active --quiet bloodstream; then systemctl reload bloodstream; fi
if put environment; then echo 'the token for the other members is new'; fi
EOF
chmod 700 /usr/local/sbin/bloodstream-tokens
for _ in $(seq 60); do if /usr/local/sbin/bloodstream-tokens; then break; fi; sleep 5; done
if [ ! -s /etc/bloodstream/tokens.json ]; then say "no tokens"; exit 1; fi

cat > /etc/systemd/system/bloodstream-tokens.service <<'EOF'
[Unit]
Description=Tokens of bloodstream from the parameter store
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/bloodstream-tokens
EOF
cat > /etc/systemd/system/bloodstream-tokens.timer <<'EOF'
[Unit]
Description=Tokens of bloodstream from the parameter store
[Timer]
OnActiveSec=5min
OnUnitActiveSec=5min
RandomizedDelaySec=30
[Install]
WantedBy=timers.target
EOF

mkdir -p /etc/systemd/system/bloodstream.service.d
# As many subjects and message ids as half of the memory holds, with about 120 bytes for each.
MAX_KEYS=$(awk '/^MemTotal:/ { printf "%d", $2 * 1024 / 2 / 120 }' /proc/meminfo)
cat > /etc/systemd/system/bloodstream.service.d/cluster.conf <<EOF
[Unit]
# Without its volume a member would begin with an empty directory.
RequiresMountsFor=/var/lib/bloodstream
AssertPathIsMountPoint=/var/lib/bloodstream
[Service]
EnvironmentFile=/etc/bloodstream/environment
ExecStart=
ExecStart=/usr/local/bin/bloodstream serve --dir /var/lib/bloodstream --listen $ADDRESS:7433 --metrics $ADDRESS:7434 --tokens /etc/bloodstream/tokens.json --node $NODE --cluster $CLUSTER --election-ms $ELECTION_MS --max-bytes $MAX_BYTES --max-keys $MAX_KEYS
Restart=always
EOF
systemctl daemon-reload
systemctl enable --now bloodstream-tokens.timer bloodstream
say "started"
