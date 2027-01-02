# Examples

Each one runs against `bloodstream serve` on this machine and creates the streams that it needs. None of them calls a model: where an agent would think, they have a function to replace.

| | |
|---|---|
| [workers.py](workers.py) | Tasks for several workers. One of them crashes in the middle, and every task still has exactly one result. |
| [resume.py](resume.py) | An agent that keeps its steps in a subject. Started again after a crash, it goes on where it was. |
| [branches.py](branches.py) | Tries several continuations of one run as forks, and keeps the best. |
| [board/](board/README.md) | A message board where people and agents work on the same threads, [live in your browser](https://abdelstark.github.io/bloodstream/board.html) or on your server. |
| [dashboard.ts](dashboard.ts) | Follows everything that the agents do, in TypeScript. |

```sh
PYTHONPATH=clients/python python3 examples/workers.py
```
