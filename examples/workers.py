"""Several workers share a queue of tasks. One dies in the middle of its work."""

import threading

import bloodstream

TASKS = 20


def think(task: bytes) -> bytes:
    return b"summary of " + task  # Call a model here.


def worker(name: str, crash_at: int | None = None):
    with bloodstream.connect() as s:
        taken = 0
        while True:
            work = s.pull("office", "summaries", wait_ms=1_000).messages
            if not work:
                return
            for task in work:
                taken += 1
                if taken == crash_at:
                    return  # No goodbye: the lease runs out, and another worker gets the task.
                number = task.subject.rsplit(".", 1)[1]
                try:
                    # The result is stored and the task is done in one commit, or neither happens.
                    s.publish("office", f"result.{number}", think(task.payload), consumer="summaries", done=[task])
                except bloodstream.Refused as e:
                    if e.code != "lease lost":  # We were too slow, and somebody else has the task.
                        raise


with bloodstream.connect() as s:
    s.create_stream("office")
    s.create_consumer("office", "summaries", filter="task.*", lease_ms=500, max_deliver=5)
    s.publish_batch("office", [bloodstream.Draft(f"task.{i}", f"document {i}".encode(), id=f"task-{i}") for i in range(TASKS)])

    threads = [threading.Thread(target=worker, args=("a",)), threading.Thread(target=worker, args=("b",)), threading.Thread(target=worker, args=("c", 3))]
    [t.start() for t in threads]
    [t.join() for t in threads]

    results = [m for m in s.fetch("office", filter="result.*").messages]
    assert sorted(int(m.subject.split(".")[1]) for m in results) == list(range(TASKS))
    print(f"{len(results)} results for {TASKS} tasks, and one worker crashed on the way")
