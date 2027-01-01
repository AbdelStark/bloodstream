"""An agent whose memory is a subject. It crashes, starts again, and goes on with the next step."""

import json

import bloodstream

PLAN = ["read the ticket", "find the order", "draft an answer", "send it"]


class Crash(Exception):
    pass


def act(step: str, memory: list[dict]) -> str:
    return f"did: {step}"  # Call a model and its tools here.


def run(name: str, crash_after: int | None = None):
    subject = f"run.{name}"
    with bloodstream.connect() as s:
        try:
            past = s.history("support", subject).messages
        except bloodstream.Refused as e:
            if e.code != "not found":
                raise
            past = []  # A new run.
        memory = [m.json() for m in past]
        last = past[-1].seq if past else 0
        for n in range(len(memory), len(PLAN)):
            if n == crash_after:
                raise Crash
            step = {"step": PLAN[n], "result": act(PLAN[n], memory)}
            # Refused if another copy of this agent has written in the meantime: two never mix.
            last = s.publish("support", subject, json.dumps(step), expect_subject=last)
            memory.append(step)
        return memory


with bloodstream.connect() as s:
    s.create_stream("support")
try:
    run("42", crash_after=2)
except Crash:
    print("crashed after 2 steps")
memory = run("42")
assert [x["step"] for x in memory] == PLAN
print("finished:", " / ".join(x["result"] for x in memory))
