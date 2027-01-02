# Runbooks

What to do when an alert of [deploy/helm/bloodstream/files/alerts.yaml](../deploy/helm/bloodstream/files/alerts.yaml) fires. Each begins with what it means for the people who use the service.

Look at the cluster from any place that reaches it, with a token of any role:

```sh
bloodstream info -s HOST:7433,HOST:7433,HOST:7433      # the primary, and the state of every stream
curl -s http://HOST:7434/readyz                         # why this one is not ready
```

Never delete files of more than one member. Two copies of three are what keeps the data.

## No primary

**Nobody can publish. Readers still get answers from every member that runs.**

A primary needs a majority: 2 of 3, or 3 of 5. `/readyz` of each member says what it waits for.

1. Are enough members running? Start the missing ones. If a pod waits for a machine or a volume, `kubectl describe pod` says why.
2. Do they reach each other on port 7433? After a change of firewall rules, network policies or DNS names, undo it.
3. Does a log say `unauthorized`? Then `BLOODSTREAM_FOLLOW_TOKEN` has no entry in the token file any more, or not the role `replica`. Put it back.
4. Does a member say that it lost data, and a second one is gone? It may not vote until it has copied everything. Bring the other one back.
5. Is a majority lost for good, disks included? See "Take the data out of a cluster" in [operations](operations.md#cluster). What only the lost members had is gone, so be sure first.

## A stream is out of service

**In a cluster the stream goes on, if the member is a follower. On a single server nobody can use this stream, and the others go on.**

1. The log of the server names the file and the reason.
2. A write failed: look at the disk and its free space, and make room. The server opens the stream again within seconds. Errors of the disk itself do not go away: replace it.
3. The files are damaged: a member of a cluster copies the stream again by itself at its next start. For a single server see [operations](operations.md#when-something-is-wrong). Do not delete anything before you have a copy.
4. Damage without a power failure means that a disk is going bad. Replace it.

## A member is down

**Nothing stops. But in a cluster of three, one more failure stops publishing.**

1. Start it again. Its log says why it ended: it ends on purpose when its disk fails.
2. If the machine or the disk is gone, start a new one with the same name, the same address and an empty directory.
3. Wait for its `/readyz` before you touch another member.

## A member does not catch up

**Nothing stops, and the member does not vote.** It lost data and copies everything.

1. Is `bloodstream_follower_behind_bytes` of this member getting smaller? Then wait. It has to copy all logs over the network.
2. Is it constant? Look at the log of the member, and at the connection to the primary.
3. Is it growing? The member is slower than the publishers. Give it the same disk and CPU as the others.

Do not replace another member meanwhile.

## The primary changes often

**Publishing pauses for 1 to 2 seconds each time.**

The others choose a new primary if it says nothing for `--election-ms`. So it was silent, or it seemed so.

1. CPU: is the process throttled? In Kubernetes, remove the CPU limit. The chart sets none.
2. Disk: a flush that takes longer than the election time looks like a dead primary. See the next but one.
3. Network: packets lost between zones.
4. If all of that is as good as it gets, raise `--election-ms` to 3000 on all members, one after the other. A failover then takes longer.

## A follower is behind

**Nothing stops as long as a majority keeps up.** If this is the only follower that is left, publishing is as slow as it is.

The same questions as for a member that does not catch up.

## The disk is slow

**Every publisher waits for the flush of the disk.**

1. Does something else use the disk? A backup, another database, a neighbour.
2. Cloud volumes have a limit for operations and for throughput, and some have credits that run out. Look at the graphs of the provider.
3. Many small publishers share one flush, so more load does not need more flushes. One slow disk in a cluster of three is hidden by the other two. Two are not.

## No backup

**The service works, but there is nothing recent to go back to.** The chart has this alert if it makes the backups.

1. `kubectl get jobs` and `kubectl logs job/…` of the last one. It says what it could not do.
2. `none of … is a primary that answers`: the cluster has no primary, or a network policy keeps the job out.
3. `No space left on device`: make the claim larger, or keep fewer copies.
4. Then make one by hand: `kubectl create job --from=cronjob/NAME-backup by-hand`.

## The disk is nearly full

**At 100 % of `--max-bytes` publishing is refused with `full`. Reading goes on.**

1. Which stream grows? See the dashboard, or `bloodstream info`.
2. Set a limit for it: `bloodstream change events --retain-bytes 50000000000`, or `--retain-ms`. The oldest messages go within seconds, for good.
3. Or make the disk larger on every member, one after the other, and then raise `--max-bytes`.
4. `removed/` in the data directory keeps deleted streams for a day, and `.torn` files next to segments can be deleted.

## Too many subjects or message ids

**At 100 % of `--max-keys` new subjects, new message ids and new queues are refused with `full`. Known subjects without ids, reading and work go on.**

1. Which stream has them? `bloodstream_stream_subjects` in the dashboard, or `bloodstream info`. If it is not the subjects, it is the ids: each is kept for one to two times `dedupe_ms` of its stream, and goes by itself.
2. A subject goes when its last message does. Set a limit: `bloodstream change events --retain-ms 2592000000`.
3. Or raise `--max-keys`. A million needs about 115 MB of memory.

## Too many connections

**New clients are turned away.**

1. Does a client open a connection for each message and never close it? One connection carries any number of requests.
2. Raise `--max-connections`, and `LimitNOFILE` with it. Each costs a few kilobytes of memory.

## Clients are disconnected

**The server closes connections itself, and its log says why.**

1. *It does not go on reading or sending.* For a minute the client took nothing of an answer, or did not finish a request. It hangs, or its machine is gone.
2. *It holds … bytes, and --max-buffers is used up.* Many clients ask for more than they read. Ask for less at once (`max_bytes`), or raise `--max-buffers` if the machine has the memory. Compare `bloodstream_buffered_bytes` with `bloodstream_max_buffers`.
3. *It was idle.* That is `--idle-seconds`. Clients connect again when they need to.

Nothing is lost by this. A publish without an answer can be sent again with the same id.

## Permission denied

**Somebody's requests are refused.** The log of the server has the name of the token, and never the token.

1. Was a token changed a moment ago? Find the client that still has the old one.
2. Does the client need more than its role? Give it a token of its own, and not a stronger one that it shares.
3. Nobody you know: take the token out of the file, send `SIGHUP`, and find out where it leaked.

## Nobody works

**Messages wait in a work queue and no worker has asked for 15 minutes.**

1. Do the workers run? Can they connect? `bloodstream_consumer_pending` is 0, so none of them holds a message.
2. The number counts messages of every subject. If the filter of the consumer leaves the newest ones out, it can stay above 0 for a while without a problem.
3. Delete a consumer that nobody uses any more.
