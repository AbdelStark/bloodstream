# bloodstream on Kubernetes

A cluster of three or more members that choose their primary themselves. Kubernetes 1.28 or later, x86-64 nodes, and a storage class with block volumes.

First a token and the secret. This token may do everything, and the members use it among themselves too. [Operations](../../../docs/operations.md#tokens) says how to make weaker ones.

```sh
bloodstream token all --role admin                # prints the token, and its entry for the file
kubectl create namespace bloodstream
kubectl -n bloodstream create secret generic bloodstream-tokens \
    --from-file=tokens.json --from-literal=follow-token=bs_…
helm install bloodstream oci://ghcr.io/abdelstark/charts/bloodstream --version 0.2.0 \
    -n bloodstream --set auth.existingSecret=bloodstream-tokens --wait
helm test bloodstream -n bloodstream --logs
```

From a checkout use `deploy/helm/bloodstream` instead of the `oci:` address. `helm install` refuses to begin without tokens, unless you say `auth.allowAnonymous=true`.

Clients take the addresses of all members, which `helm install` prints, and find the primary among them. They must run in the same Kubernetes cluster, or in a network that reaches pods by their names.

## What it sets up

- A StatefulSet with a volume for each member. Members do not share a machine, and spread over zones if they can.
- Pods without root, without capabilities, with a read only file system, as the `restricted` pod security standard asks.
- A network policy: clients of the same namespace by default, see `networkPolicy.clientsFrom`. The members talk to each other and to the DNS, and to nobody else.
- A disruption budget, so that draining machines takes one member at a time.
- With `serviceMonitor.enabled`, `prometheusRule.enabled` and `dashboard.enabled`: metrics, alerts and a dashboard for the Prometheus operator and the sidecar of Grafana.
- Publishing stops when the logs have 80 % of the volume, so that it never fills up. See `server.maxBytes`.

[values.yaml](values.yaml) explains every value.

## Later

| | |
|---|---|
| **Upgrade** | `helm upgrade` with the new version. Members restart one by one, each only when the one before has caught up, and a primary hands over before it stops. |
| **New tokens** | Change the secret, then `helm upgrade --reuse-values --set auth.revision=2`, with a new number each time. |
| **A lost volume** | Delete the claim and the pod of that member. It copies everything from the others. One member at a time. |
| **More members** | Not possible in a running cluster. The chart refuses. Found a new one from a [backup](../../../docs/operations.md#backup). |
| **Larger volumes** | If the class allows it, make each claim larger with `kubectl edit pvc`. Then delete the StatefulSet with `--cascade=orphan`, and `helm upgrade` with the new size. |
| **Uninstall** | The volumes stay, unless `persistence.whenDeleted` is `Delete`. |

`tests/kubernetes.sh` does an upgrade, deletes the pod of the primary and throws a volume away, in every change of this chart, while a client publishes. It checks that nothing confirmed is missing.
