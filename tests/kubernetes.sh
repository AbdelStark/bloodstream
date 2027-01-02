#!/bin/sh
# Installs the chart and then does to it what happens in real life, while a client publishes: deletes the
# pod of the primary, upgrades, and throws a volume away. It uses the current context of kubectl, and an image
# that its nodes have already. Usage: tests/kubernetes.sh IMAGE [NAMESPACE]
set -eu
cd "$(dirname "$0")/.."
image=$1
space=${2:-bloodstream-test}
k="kubectl --namespace $space"
chart=deploy/helm/bloodstream
work=$(mktemp -d)
names="bloodstream-0 bloodstream-1 bloodstream-2"
servers=
for n in $names; do servers=$servers${servers:+,}$n.bloodstream-peers.$space.svc.cluster.local:7433; done

finish() {
  code=$?
  if [ "$code" != 0 ]; then
    $k get pods,pvc --output wide || true; $k get events --sort-by .lastTimestamp | tail -40 || true
    for n in $names witness; do echo "--- $n"; $k logs --tail 40 "$n" || true; $k logs --previous --tail 20 "$n" 2> /dev/null || true; done
  fi
  kubectl delete namespace "$space" --wait=false > /dev/null || true
  rm -rf "$work"
  exit "$code"
}
trap finish EXIT
say() { echo; echo "== $*"; }

kubectl create namespace "$space"
# The strictest rules that Kubernetes has for pods.
kubectl label namespace "$space" pod-security.kubernetes.io/enforce=restricted

say "without a decision about tokens it refuses"
if helm template x "$chart" > /dev/null 2>&1; then echo "it did not" >&2; exit 1; fi

token=bs_$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
printf '[{"name": "all", "sha256": "%s", "role": "admin", "streams": []}]' "$(printf %s "$token" | sha256sum | cut -d' ' -f1)" > "$work/tokens.json"
$k create secret generic tokens --from-file=tokens.json="$work/tokens.json" --from-literal=follow-token="$token"
install() {
  helm upgrade --install bloodstream "$chart" --namespace "$space" --wait --timeout 5m --set auth.existingSecret=tokens \
    --set image.repository="${image%:*}" --set image.tag="${image##*:}" --set image.pullPolicy=Never \
    --set backup.enabled=true --set backup.size=1Gi --set persistence.size=1Gi --set persistence.whenDeleted=Delete --set resources.requests.cpu=50m \
    --set-json 'networkPolicy.metricsFrom=[{"ipBlock": {"cidr": "0.0.0.0/0"}}]' "$@"
}
say install
install
helm test bloodstream --namespace "$space" --logs

witness() {
  $k delete pod witness --ignore-not-found > /dev/null
  $k create configmap witness --from-file=tests/witness.py --from-file=clients/python/bloodstream.py --dry-run=client --output yaml | $k apply --filename - > /dev/null
  sed -e "s/SECONDS/$1/" -e "s/SERVERS/$servers/" -e "s/, \"STREAM\"/${2:+, \"$2\"}/" <<'POD' | $k apply --filename - > /dev/null
apiVersion: v1
kind: Pod
metadata:
  name: witness
spec:
  restartPolicy: Never
  terminationGracePeriodSeconds: 1
  securityContext: { runAsNonRoot: true, runAsUser: 1000, seccompProfile: { type: RuntimeDefault } }
  containers:
    - name: witness
      image: python:3.13-alpine
      command: [python3, -B, /test/witness.py, "SECONDS", "SERVERS", "STREAM"]
      env: [{ name: BLOODSTREAM_TOKEN, valueFrom: { secretKeyRef: { name: tokens, key: follow-token } } }]
      securityContext: { allowPrivilegeEscalation: false, capabilities: { drop: [ALL] } }
      volumeMounts: [{ name: test, mountPath: /test }]
  volumes: [{ name: test, configMap: { name: witness } }]
POD
  for _ in $(seq 120); do if $k logs witness 2> /dev/null | grep -q publishing; then return; fi; sleep 1; done
  echo "the client never began" >&2; exit 1
}
witnessed() {
  for _ in $(seq 180); do
    case $($k get pod witness --output 'jsonpath={.status.phase}') in
      Succeeded) $k logs witness | tail -1; return ;;
      Failed) exit 1 ;;
    esac
    sleep 1
  done
  echo "the client never ended" >&2; exit 1
}
# The server image has no shell, so the API server fetches the metrics. It is no pod, and the default of
# networkPolicy.metricsFrom lets only pods in.
metric() { kubectl get --raw "/api/v1/namespaces/$space/pods/$1:7434/proxy/metrics" | sed -n "s/^bloodstream_$2 //p"; }
primary() { for n in $names; do if [ "$(metric "$n" cluster_primary)" = 1 ]; then echo "$n"; fi; done; }

say "the pod of the primary is deleted"
witness 15
old=$(primary)
$k delete pod "$old"
witnessed
$k rollout status statefulset bloodstream --timeout 3m
echo "the primary was $old and is $(primary)"

say "an upgrade replaces every member"
witness 60
before=$($k get pods --selector app.kubernetes.io/name=bloodstream --output 'jsonpath={.items[*].metadata.uid}')
install --set auth.revision=2
after=$($k get pods --selector app.kubernetes.io/name=bloodstream --output 'jsonpath={.items[*].metadata.uid}')
for id in $before; do case $after in *"$id"*) echo "a member was not replaced" >&2; exit 1 ;; esac; done
witnessed

say "a volume is lost"
witness 20
lost=$(primary)
$k delete pvc "data-$lost" --wait=false
$k delete pod "$lost"
witnessed
$k rollout status statefulset bloodstream --timeout 3m
for _ in $(seq 60); do if [ "$(metric "$lost" cluster_joined)" = 1 ]; then break; fi; sleep 1; done
[ "$(metric "$lost" cluster_joined)" = 1 ]
echo "$lost copied everything and votes again"

say "everything is lost but the backup"
witness 3 kept
witnessed
$k create job --from=cronjob/bloodstream-backup by-hand > /dev/null
$k wait --for=condition=complete --timeout 3m job/by-hand > /dev/null
$k logs job/by-hand | tail -2
helm uninstall bloodstream --namespace "$space" --wait
$k delete pvc --selector app.kubernetes.io/name=bloodstream --wait > /dev/null
install --set restore.fromClaim=bloodstream-backup --set persistence.whenDeleted=Retain
witness 3 kept
witnessed
$k logs witness | grep "^[1-9][0-9]* messages were there"
# Once more: what is there already is never overwritten.
helm uninstall bloodstream --namespace "$space" --wait
if install --set restore.fromClaim=bloodstream-backup > "$work/again" 2>&1; then echo "it was" >&2; exit 1; fi
grep "exists already" "$work/again"
install

say "the number of members cannot be changed"
if install --set replicas=5 > "$work/five" 2>&1; then echo "it was" >&2; exit 1; fi
grep -q "cannot be changed" "$work/five"
echo; echo ok
