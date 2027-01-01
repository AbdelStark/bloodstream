"""Tries several continuations of one run. A fork costs one small record, however long the run is."""

import bloodstream


def score(history: list[bloodstream.Message]) -> int:
    return len(history[-1].payload)  # Ask a model or run the tests here.


with bloodstream.connect() as s:
    s.create_stream("lab")
    for step in (b"the tests fail", b"the cause is a missing lock"):
        point = s.publish("lab", "fix", step)

    ideas = [b"add a lock", b"use one thread for all writes", b"retry"]
    for i, idea in enumerate(ideas):
        s.fork("lab", "fix", f"try.{i}", at=point)
        s.publish("lab", f"try.{i}", idea)

    branches = [s.history("lab", f"try.{i}").messages for i in range(len(ideas))]
    assert all([m.payload for m in b[:2]] == [b"the tests fail", b"the cause is a missing lock"] for b in branches)
    best = max(branches, key=score)
    s.publish("lab", "fix", best[-1].payload, expect_subject=point)
    print("kept:", " / ".join(m.payload.decode() for m in s.history("lab", "fix").messages))
